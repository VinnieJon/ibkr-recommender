"""candidates.db version 1 and state.db version 6 (candidates t02): the contract's statements, the
rows they refuse, and the files moving forward.

The contract is ``docs/modules/candidates/features/candidates/data-model.md``. Migrations run forward only (ADR 0004),
so a shape that drifts from what was reviewed cannot be rolled back afterwards. Synthetic
identifiers only.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.contract import contract_sql, normalised
from trading_agent.state import backup, migrations
from trading_agent.state.migrations import (
    SchemaVersionError,
    apply_candidates_migrations,
    apply_disclosures_migrations,
    apply_migrations,
    connect,
    read_version,
)
from trading_agent.state.schema import (
    CANDIDATES_SCHEMA_VERSION,
    CANDIDATES_V1,
    CANDIDATES_V2,
    CANDIDATES_V3,
    CANDIDATES_V4,
    SCHEMA_V6,
)

CONTRACT = (
    Path(__file__).resolve().parents[1] / "docs" / "modules" / "candidates" / "features" / "candidates" / "data-model.md"
)
ADDITIONS = (
    Path(__file__).resolve().parents[1]
    / "docs"
    / "modules"
    / "candidates"
    / "features"
    / "candidates-additions"
    / "data-model.md"
)

TABLES = {
    "schema_version",
    "selections",
    "selection_failures",
    "companies",
    "candidates",
    "findings",
    # version 4, the report conclusion
    "report_conclusions",
    "estimates",
    "estimate_requests",
}
INDEXES = {"report_conclusions_shown", "estimate_requests_asked"}
CIK = "0000000001"


# ------------------------------------------------------------------------ the contract
@pytest.mark.parametrize(
    ("heading", "statements"),
    [("`candidates.db` version 1", CANDIDATES_V1), ("`state.db`: the rules", SCHEMA_V6)],
)
def test_every_statement_matches_the_contract(heading: str, statements: tuple[str, ...]) -> None:
    expected = normalised(contract_sql(CONTRACT, heading))
    assert [s for stmt in statements for s in normalised(stmt)] == expected
    # One statement per entry: the runner executes them one by one.
    assert all(len(normalised(stmt)) == 1 for stmt in statements)


# ----------------------------------------------------------------------- the file itself
def _names(db: Path, kind: str) -> set[str]:
    conn = connect(db)
    try:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = ? AND name NOT LIKE 'sqlite_%'", (kind,)
        ).fetchall()
    finally:
        conn.close()
    return {r[0] for r in rows}


def _dump(db: Path) -> list[tuple[str, ...]]:
    conn = connect(db)
    try:
        rows = conn.execute("SELECT type, name, sql FROM sqlite_master ORDER BY name").fetchall()
        versions = conn.execute("SELECT version FROM schema_version").fetchall()
    finally:
        conn.close()
    return [*rows, *(("version", str(v[0]), "") for v in versions)]


def test_a_fresh_file_reaches_its_version_with_every_table(tmp_path: Path) -> None:
    db = tmp_path / "candidates.db"
    assert apply_candidates_migrations(db) == CANDIDATES_SCHEMA_VERSION == 4
    assert _names(db, "table") == TABLES
    assert _names(db, "index") == INDEXES


def test_applying_twice_changes_nothing(tmp_path: Path) -> None:
    db = tmp_path / "candidates.db"
    apply_candidates_migrations(db)
    before = _dump(db)
    assert apply_candidates_migrations(db) == CANDIDATES_SCHEMA_VERSION
    assert _dump(db) == before


def test_every_version_up_to_the_current_one_is_defined() -> None:
    assert set(migrations.CANDIDATES_MIGRATIONS) == set(range(1, CANDIDATES_SCHEMA_VERSION + 1))


def test_the_three_files_are_never_confused(tmp_path: Path) -> None:
    # A path swapped in the settings is refused, every way round (ADR 0013's markers).
    state, disclosures, candidates = (tmp_path / f"{n}.db" for n in ("s", "d", "c"))
    apply_migrations(state)
    apply_disclosures_migrations(disclosures)
    apply_candidates_migrations(candidates)
    for other in (state, disclosures):
        with pytest.raises(SchemaVersionError, match=r"is not a candidates\.db"):
            apply_candidates_migrations(other)
    with pytest.raises(SchemaVersionError, match=r"is not a state\.db"):
        apply_migrations(candidates)
    with pytest.raises(SchemaVersionError, match=r"is not a disclosures\.db"):
        apply_disclosures_migrations(candidates)


def test_a_newer_file_is_refused(tmp_path: Path) -> None:
    db = tmp_path / "candidates.db"
    apply_candidates_migrations(db)
    conn = connect(db)
    try:
        with conn:
            conn.execute("INSERT INTO schema_version (version, applied_at) VALUES (5, 't')")
    finally:
        conn.close()
    with pytest.raises(SchemaVersionError, match=r"^candidates\.db .*5 > supported 4"):
        apply_candidates_migrations(db)


# ---------------------------------------------------------------- what the schema refuses
def _insert(conn: sqlite3.Connection, table: str, row: dict[str, Any]) -> None:
    columns = ", ".join(row)
    marks = ", ".join("?" for _ in row)
    with conn:
        conn.execute(f"INSERT INTO {table} ({columns}) VALUES ({marks})", tuple(row.values()))


# One row each table accepts; every case below changes it in one way only.
GOOD: dict[str, dict[str, Any]] = {
    "selections": {"started_at": "t", "status": "RUNNING", "month": "2026-11", "method": "{}"},
    "selection_failures": {"selection_id": 1, "check_name": "debt", "failed": 3, "unknown": 2},
    "companies": {
        "selection_id": 1,
        "cik": "0000000002",
        "ticker": "TWO",
        "name": "Two Co",
        "exchange": "NYSE",
        "sic": 3571,
    },
    "candidates": {
        "selection_id": 1,
        "rank": 2,
        "cik": "0000000002",
        "ticker": "TWO",
        "price": 50.0,
        "price_session": "2026-10-30",
        "price_source": "BROKER",
        "market_value": 5e9,
        "pe": 12.0,
        "roc": 0.15,
        "margin": 0.2,
        "margin_avg5": 0.19,
        "net_debt_to_ebitda": -0.4,
        "fcf_years": 5,
        "revenue_growth5": 0.4,
        "tenk_url": "https://www.sec.gov/Archives/edgar/data/2/x.htm",
        "newest_filed": "2026-08-01",
        "figures": "[]",
    },
    "findings": {
        "selection_id": 1,
        "cik": "0000000002",
        "kind": "WARNING",
        "what": "restatement (8-K item 4.02)",
        "filing_url": "https://www.sec.gov/Archives/edgar/data/2/y.htm",
        "filed": "2026-11-10",
        "found_at": "t",
    },
    "report_conclusions": {
        "cik": "0000000002",
        "period_end": "2026-09-30",
        "ticker": "TWO",
        "quarter": "Q3 FY2026",
        "form": "10-Q",
        "accession": "0000000002-26-000009",
        "report_url": "https://www.sec.gov/Archives/edgar/data/2/q.htm",
        "filed": "2026-11-05",
        "revenue_state": "IMPROVED",
        "margin_state": "UNCHANGED",
        "eps_state": "PENDING",
        "improved": 1,
        "figures": "[]",
        "news": 1,
        "change": "NEW",
        "shown_at": "t",
    },
    "estimates": {"ticker": "TWO", "fiscal_end": "2026-09-30", "read_at": "t"},
    "estimate_requests": {"ticker": "TWO", "asked_at": "t", "outcome": "ANSWERED"},
}


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    """A version-1 file with a selection, and one row in every table a key or a CHECK reaches."""
    db = tmp_path / "candidates.db"
    apply_candidates_migrations(db)
    c = connect(db)
    _insert(c, "selections", {**GOOD["selections"], "id": 1})
    _insert(c, "selection_failures", {**GOOD["selection_failures"], "check_name": "roc"})
    _insert(c, "companies", {**GOOD["companies"], "cik": CIK, "ticker": "ONE"})
    _insert(c, "candidates", {**GOOD["candidates"], "rank": 1, "cik": CIK, "ticker": "ONE"})
    _insert(c, "findings", {**GOOD["findings"], "cik": CIK, "what": "late filing (NT 10-Q)"})
    _insert(c, "report_conclusions", {**GOOD["report_conclusions"], "cik": CIK})
    _insert(c, "estimates", {**GOOD["estimates"], "ticker": "ONE"})
    yield c
    c.close()


FK = "FOREIGN KEY constraint failed"
CHECK = "CHECK constraint failed"
UNIQUE = "UNIQUE constraint failed"
REFUSED: list[tuple[str, dict[str, Any], str, str]] = [
    ("selections", {"status": "DONE"}, CHECK, "an unknown selection status"),
    ("selections", {"method": None}, "NOT NULL", "a selection without its thresholds"),
    ("selection_failures", {"selection_id": 9}, FK, "failures of an unknown selection"),
    ("selection_failures", {"check_name": "roc"}, UNIQUE, "a check counted twice"),
    ("companies", {"selection_id": 9}, FK, "a company of an unknown selection"),
    ("companies", {"cik": "2"}, CHECK, "a CIK not zero-padded to ten digits"),
    ("companies", {"cik": CIK}, UNIQUE, "a company twice in one universe"),
    ("candidates", {"selection_id": 9}, FK, "a candidate of an unknown selection"),
    ("candidates", {"rank": 0}, CHECK, "rank 0"),
    ("candidates", {"rank": 1}, UNIQUE, "one rank twice"),
    ("candidates", {"cik": CIK}, UNIQUE, "one company ranked twice"),
    ("candidates", {"price_source": "YAHOO"}, CHECK, "a price from a source not named"),
    ("candidates", {"fcf_years": -1}, CHECK, "a negative count of years"),
    ("candidates", {"figures": None}, "NOT NULL", "a candidate without its figures"),
    ("findings", {"selection_id": 9}, FK, "a finding of an unknown selection"),
    ("findings", {"kind": "OPINION"}, CHECK, "a finding neither warning, note nor report"),
    ("findings", {"cik": CIK, "what": "late filing (NT 10-Q)"}, UNIQUE, "one finding twice"),
    ("report_conclusions", {"cik": CIK}, "UNIQUE|PRIMARY KEY", "one quarter concluded twice"),
    ("report_conclusions", {"form": "8-K"}, CHECK, "a conclusion of a form not a report"),
    ("report_conclusions", {"revenue_state": "BETTER"}, CHECK, "a state not known"),
    ("report_conclusions", {"margin_state": "NO_ESTIMATE"}, CHECK, "a figure without an estimate"),
    ("report_conclusions", {"eps_state": "UNKNOWN"}, CHECK, "an estimate's own word only"),
    ("report_conclusions", {"announced_from": "PRESS"}, CHECK, "an announced day from elsewhere"),
    ("report_conclusions", {"improved": 4}, CHECK, "more than 3 improved"),
    ("report_conclusions", {"facts_misses": -1}, CHECK, "a negative count of days"),
    ("report_conclusions", {"eps_misses": -1}, CHECK, "a negative count of days, the estimate's"),
    ("report_conclusions", {"news": 2}, CHECK, "news neither 0 nor 1"),
    ("report_conclusions", {"change": "MOVED"}, CHECK, "a change not named"),
    ("report_conclusions", {"shown_at": None}, "NOT NULL", "a conclusion never shown"),
    ("estimates", {"ticker": "ONE"}, "UNIQUE|PRIMARY KEY", "one quarter kept twice"),
    ("estimate_requests", {"outcome": "TIMEOUT"}, CHECK, "a request's outcome not named"),
    ("estimate_requests", {"asked_at": None}, "NOT NULL", "a request not dated"),
]


@pytest.mark.parametrize(
    ("table", "change", "kind"),
    [(t, c, k) for t, c, k, _ in REFUSED],
    ids=[why for _, _, _, why in REFUSED],
)
def test_the_schema_refuses(
    conn: sqlite3.Connection, table: str, change: dict[str, Any], kind: str
) -> None:
    with pytest.raises(sqlite3.IntegrityError, match=kind):
        _insert(conn, table, {**GOOD[table], **change})
    _insert(conn, table, GOOD[table])


def test_more_than_five_years_of_free_cash_flow_can_be_stored(conn: sqlite3.Connection) -> None:
    # T5 is a setting (PRD §8): the first draft's CHECK of 4 to 5 would have failed a selection run
    # with "3 of 5" — or "7 of 8" — on its first such candidate (data-model.md, the corrections).
    for rank, years in ((2, 3), (3, 8)):
        row = {**GOOD["candidates"], "rank": rank, "cik": f"00000000{rank}0", "fcf_years": years}
        _insert(conn, "candidates", row)


# ---------------------------------------------------------------- state.db, forward to 6
def _state_at_5(db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as m:
        m.setattr(migrations, "CURRENT_SCHEMA_VERSION", 5)
        assert apply_migrations(db) == 5
    conn = connect(db)
    try:
        with conn:
            conn.execute(
                "INSERT INTO runs (started_at, status) VALUES ('2026-10-23T13:45:00Z', 'OK')"
            )
            conn.execute(
                "INSERT INTO trail_in_force (account_id, symbol, pct, source, since)"
                " VALUES ('DU1000001', 'NUKO', 12, 'MINE', 't')"
            )
            conn.execute(
                "INSERT INTO hwm (account_id, symbol, hwm_price, hwm_set_at) "
                "VALUES ('DU1000001', 'NUKO', 140, 't')"
            )
    finally:
        conn.close()


def test_a_version_5_file_moves_to_6_with_its_rows_intact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "state.db"
    _state_at_5(db, monkeypatch)
    with monkeypatch.context() as m:  # this version's step alone; 7 has its own test (Iter 7)
        m.setattr(migrations, "CURRENT_SCHEMA_VERSION", 6)
        assert apply_migrations(db) == 6
    conn = connect(db)
    try:
        assert conn.execute("SELECT status FROM runs").fetchall() == [("OK",)]
        assert conn.execute("SELECT symbol, pct, source FROM trail_in_force").fetchall() == [
            ("NUKO", 12.0, "MINE")
        ]
        assert conn.execute("SELECT hwm_price FROM hwm").fetchall() == [(140.0,)]
        assert conn.execute("SELECT COUNT(*) FROM rules_in_force").fetchone() == (0,)
        assert conn.execute("SELECT COUNT(*) FROM rules_events").fetchone() == (0,)
    finally:
        conn.close()


def test_the_copy_before_the_deploy_takes_the_file_back_to_5(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Runbook, Moving to a newer version, step 5; rollback plan 4g: the only way back.
    db = tmp_path / "state.db"
    _state_at_5(db, monkeypatch)
    backup.save(db, "deploy-2026-11-01")
    apply_migrations(db)
    backup.restore(db, "deploy-2026-11-01")
    conn = connect(db)
    try:
        assert read_version(conn) == 5
        assert conn.execute("SELECT COUNT(*) FROM runs").fetchone() == (1,)
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "rules_in_force" not in tables
    finally:
        conn.close()


@pytest.fixture
def state(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    db = tmp_path / "state.db"
    apply_migrations(db)
    c = connect(db)
    try:
        with c:
            c.execute("INSERT INTO runs (id, started_at, status) VALUES (1, 't', 'RUNNING')")
        yield c
    finally:
        c.close()


@pytest.mark.parametrize(
    ("rule", "pct", "since_run", "kind"),
    [
        ("MAX_PER_SECTOR", 10.0, 1, CHECK),
        ("MAX_PER_COMPANY", 0.5, 1, CHECK),
        ("MAX_PER_COMPANY", 0.1, 1, CHECK),  # a fraction where a percent belongs
        ("MAX_PER_COMPANY", 100.5, 1, CHECK),
        ("MAX_PER_INDUSTRY", 25.0, 99, FK),
    ],
)
def test_a_rule_in_force_is_one_of_two_a_percent_from_1_to_100_and_set_by_a_run(
    state: sqlite3.Connection, rule: str, pct: float, since_run: int, kind: str
) -> None:
    with pytest.raises(sqlite3.IntegrityError, match=kind):
        _insert(state, "rules_in_force", {"rule": rule, "pct": pct, "since_run": since_run})


def test_the_bounds_are_rules_and_each_rule_is_held_once(state: sqlite3.Connection) -> None:
    _insert(state, "rules_in_force", {"rule": "MAX_PER_COMPANY", "pct": 1.0, "since_run": 1})
    _insert(state, "rules_in_force", {"rule": "MAX_PER_INDUSTRY", "pct": 100.0, "since_run": 1})
    with pytest.raises(sqlite3.IntegrityError, match=UNIQUE):
        _insert(state, "rules_in_force", {"rule": "MAX_PER_COMPANY", "pct": 5.0, "since_run": 1})


@pytest.mark.parametrize(
    ("change", "kind"),
    [({"kind": "IGNORED"}, CHECK), ({"run_id": 99}, FK), ({"rule": None}, "NOT NULL")],
)
def test_a_rule_event_is_of_a_known_kind_and_of_a_run(
    state: sqlite3.Connection, change: dict[str, Any], kind: str
) -> None:
    good = {
        "run_id": 1,
        "rule": "MAX_PER_COMPANY",
        "kind": "REFUSED",
        "value": "abc",
        "reason": "x",
    }
    _insert(state, "rules_events", good)
    with pytest.raises(sqlite3.IntegrityError, match=kind):
        _insert(state, "rules_events", {**good, **change})


# --------------------------------------------- versions 2 and 3: candidates-additions drop 1
def test_version_2_matches_the_additions_contract() -> None:
    expected = normalised(contract_sql(ADDITIONS, "`candidates.db` version 2 — drop 1"))
    assert [s for stmt in CANDIDATES_V2 for s in normalised(stmt)] == expected
    assert all(len(normalised(stmt)) == 1 for stmt in CANDIDATES_V2)


def test_version_3_matches_the_additions_contract() -> None:
    # t04: the growth figures' reasons, a version of their own — the merged version 2 is not edited.
    heading = "`candidates.db` version 3 — drop 1, the growth reasons"
    expected = normalised(contract_sql(ADDITIONS, heading))
    assert [s for stmt in CANDIDATES_V3 for s in normalised(stmt)] == expected
    assert all(len(normalised(stmt)) == 1 for stmt in CANDIDATES_V3)


def test_version_4_matches_the_additions_contract() -> None:
    expected = normalised(contract_sql(ADDITIONS, "`candidates.db` version 4 — drop 2"))
    assert [s for stmt in CANDIDATES_V4 for s in normalised(stmt)] == expected
    assert all(len(normalised(stmt)) == 1 for stmt in CANDIDATES_V4)


V2_COLUMNS = (
    "dividend",
    "dividend_yield",
    "dividend_mark",
    "revenue_growth1",
    "revenue_cagr3",
    "growth_label",
)
V3_COLUMNS = ("revenue_growth1_why", "revenue_cagr3_why")
DROP_1_COLUMNS = V2_COLUMNS + V3_COLUMNS


def _columns(db: Path, table: str) -> list[str]:
    conn = connect(db)
    try:
        return [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
    finally:
        conn.close()


def _version_1_with_a_candidate(db: Path, *, up_to: int = 1) -> None:
    """A file as the host holds it before drop 1 — version 1, a selection with one candidate — or,
    with ``up_to=2``, as a copy migrated to version 2 before version 3 existed."""
    conn = connect(db)
    try:
        with conn:
            for stmt in CANDIDATES_V1:
                conn.execute(stmt)
            conn.execute("INSERT INTO schema_version (version, applied_at) VALUES (1, 't')")
            conn.execute(
                "INSERT INTO selections (id, month, started_at, status, method) "
                "VALUES (1, '2026-11', 't', 'OK', '{}')"
            )
            conn.execute(
                "INSERT INTO candidates (selection_id, rank, cik, ticker, price, price_session, "
                "price_source, market_value, pe, pfcf, roc, margin, margin_avg5, "
                "net_debt_to_ebitda, fcf_years, revenue_growth5, tenk_url, newest_filed, figures) "
                "VALUES (1, 1, ?, 'T1', 50, '2026-10-30', 'BROKER', 5e9, 11, 12, 0.15, 0.21, "
                "0.2, -0.4, 5, 0.35, 'https://www.sec.gov/Archives/edgar/data/1/10k.htm', "
                "'2026-08-01', '[]')",
                (CIK,),
            )
            if up_to >= 2:
                for stmt in CANDIDATES_V2:
                    conn.execute(stmt)
                conn.execute("INSERT INTO schema_version (version, applied_at) VALUES (2, 't')")
                conn.execute(
                    "UPDATE candidates SET dividend = 'YES', dividend_yield = 0.027, "
                    "revenue_growth1 = 0.124, revenue_cagr3 = 0.131, growth_label = 'GROWING'"
                )
    finally:
        conn.close()


def _drop_1_row(db: Path) -> tuple[object, ...]:
    conn = connect(db)
    try:
        row = conn.execute(
            f"SELECT ticker, {', '.join(DROP_1_COLUMNS)} FROM candidates WHERE cik = ?", (CIK,)
        ).fetchone()
    finally:
        conn.close()
    return tuple(row)


def test_a_version_1_file_gains_the_columns_last_and_keeps_its_rows(tmp_path: Path) -> None:
    db = tmp_path / "candidates.db"
    _version_1_with_a_candidate(db)
    assert apply_candidates_migrations(db) == 4
    assert tuple(_columns(db, "candidates")[-len(DROP_1_COLUMNS) :]) == DROP_1_COLUMNS
    # A selection made before drop 1 has no dividend or growth: the tab says so, nothing is guessed.
    assert _drop_1_row(db) == ("T1", *(None,) * len(DROP_1_COLUMNS))


def test_a_version_2_file_gains_the_growth_reasons_and_keeps_its_rows(tmp_path: Path) -> None:
    # A copy migrated to version 2 as t01 merged it moves to 3: the two reasons appended last, its
    # rows and their figures as they were.
    db = tmp_path / "candidates.db"
    _version_1_with_a_candidate(db, up_to=2)
    assert apply_candidates_migrations(db) == 4
    assert tuple(_columns(db, "candidates")[-len(V3_COLUMNS) :]) == V3_COLUMNS
    assert _drop_1_row(db) == ("T1", "YES", 0.027, None, 0.124, 0.131, "GROWING", None, None)


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("dividend", "MAYBE"),
        ("dividend_mark", "SPECIAL"),
        ("growth_label", "FAST"),
        ("revenue_growth1_why", "NONE"),
        ("revenue_cagr3_why", "too few years"),  # the code is stored, never the words
    ],
)
def test_drop_1s_columns_refuse_a_word_they_do_not_know(
    tmp_path: Path, column: str, value: str
) -> None:
    db = tmp_path / "candidates.db"
    _version_1_with_a_candidate(db)
    apply_candidates_migrations(db)
    conn = connect(db)
    try:
        with pytest.raises(sqlite3.IntegrityError), conn:
            conn.execute(f"UPDATE candidates SET {column} = ? WHERE cik = ?", (value, CIK))
    finally:
        conn.close()


# ------------------------------------------------------------------ version 4: drop 2
def _version_3_with_findings(db: Path) -> None:
    """A file as the host holds it after drop 1: version 3, a selection with a candidate and two
    findings, the second's id past a gap, as ids stand after a rolled-back insert."""
    with pytest.MonkeyPatch.context() as m:
        m.setattr(migrations, "CANDIDATES_SCHEMA_VERSION", 3)
        assert apply_candidates_migrations(db) == 3
    conn = connect(db)
    try:
        _insert(conn, "selections", {**GOOD["selections"], "id": 1, "status": "OK"})
        _insert(conn, "candidates", {**GOOD["candidates"], "rank": 1, "cik": CIK, "ticker": "ONE"})
        _insert(conn, "findings", {**GOOD["findings"], "id": 3, "cik": CIK})
        _insert(
            conn,
            "findings",
            {**GOOD["findings"], "id": 7, "cik": CIK, "kind": "NOTE", "quote": "word for word"},
        )
    finally:
        conn.close()


def _findings(db: Path) -> list[tuple[object, ...]]:
    conn = connect(db)
    try:
        return conn.execute("SELECT * FROM findings ORDER BY id").fetchall()
    finally:
        conn.close()


def test_a_version_3_file_moves_to_4_keeping_its_findings_and_their_ids(tmp_path: Path) -> None:
    db = tmp_path / "candidates.db"
    _version_3_with_findings(db)
    before = _findings(db)
    assert [row[0] for row in before] == [3, 7]
    assert apply_candidates_migrations(db) == 4
    assert _findings(db) == before
    assert _names(db, "table") == TABLES
    # The rebuilt table is the version-1 table with one more kind: its columns and its key as they
    # were, a REPORT accepted and a word it does not know still refused.
    assert _columns(db, "findings") == [
        "id",
        "selection_id",
        "cik",
        "kind",
        "what",
        "filing_url",
        "filed",
        "found_at",
        "quote",
    ]
    conn = connect(db)
    try:
        _insert(conn, "findings", {**GOOD["findings"], "cik": CIK, "kind": "REPORT"})
        assert conn.execute("SELECT MAX(id) FROM findings").fetchone() == (8,)
        with pytest.raises(sqlite3.IntegrityError, match=UNIQUE):
            _insert(conn, "findings", {**GOOD["findings"], "cik": CIK, "kind": "REPORT"})
        with pytest.raises(sqlite3.IntegrityError, match=CHECK):
            _insert(conn, "findings", {**GOOD["findings"], "kind": "OPINION"})
        with pytest.raises(sqlite3.IntegrityError, match=FK):
            _insert(conn, "findings", {**GOOD["findings"], "selection_id": 9, "kind": "REPORT"})
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    finally:
        conn.close()


def test_the_copy_before_drop_2_takes_the_file_back_to_3(tmp_path: Path) -> None:
    # Runbook, Moving to a newer version: the copy made before the deploy is the only way back.
    db = tmp_path / "candidates.db"
    _version_3_with_findings(db)
    backup.save(db, "deploy-2026-12-01")
    apply_candidates_migrations(db)
    backup.restore(db, "deploy-2026-12-01")
    conn = connect(db)
    try:
        assert read_version(conn) == 3
    finally:
        conn.close()
    assert [row[0] for row in _findings(db)] == [3, 7]
