"""disclosures.db version 1 (Iter 4 t05): the contract's statements, and the rows they refuse.

The contract is ``docs/modules/signals/features/iter4-insider-signals/data-model.md``; the schema is forward only
(ADR 0004), so a shape that drifts from what was reviewed cannot be rolled back afterwards. Rows use
synthetic identifiers only, as the contract's § Test fixtures requires.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.contract import contract_sql, normalised

from trading_agent.state import migrations
from trading_agent.state.migrations import (
    SchemaVersionError,
    apply_disclosures_migrations,
    apply_migrations,
    connect,
)
from trading_agent.state.schema import (
    DISCLOSURES_SCHEMA_VERSION,
    DISCLOSURES_V1,
    DISCLOSURES_V3,
    SCHEMA_V4,
)

CONTRACT = (
    Path(__file__).resolve().parents[1]
    / "docs"
    / "modules"
    / "signals"
    / "features"
    / "iter4-insider-signals"
    / "data-model.md"
)

TABLES = {
    "schema_version",
    "collections",
    "checks",
    "bulk_quarters",
    "issuers",
    "insiders",
    "filings",
    "purchases",
    "trade_months",
    "daily_bars",
    "shares_outstanding",
    "price_symbol_months",
    "congressional_reports",
    "congressional_trades",
    "insider_labels",
    "purchase_exclusions",
    "signals",
    "signal_purchases",
    "lines",
    "verdicts",
    "verdict_stats",
    "earnings_calendar",
    "verdict_exclusions",
    "verdict_leads",
}
INDEXES = {
    "idx_checks_source_time",
    "idx_checks_collection",
    "idx_filings_issuer",
    "idx_filings_unaccepted",
    "idx_purchases_owner",
    "idx_signals_issuer",
    "idx_signals_open",
    "idx_signal_purchases_purchase",
    "idx_verdicts_formed",
    "idx_verdicts_line",
}

ISSUER = "0000000001"
INSIDER = "0000000002"
FILING = "0000000001-26-000001"
REPORT = "HOUSE:00000001"
UNKNOWN = "9999999999"


# ------------------------------------------------------------------------ the contract
def _normalised(sql: str) -> list[str]:
    return normalised(sql)


def _contract_sql(heading: str) -> str:
    return contract_sql(CONTRACT, heading)


def test_every_statement_matches_the_contract() -> None:
    expected = _normalised(_contract_sql("`disclosures.db` version 1"))
    actual = [s for stmt in DISCLOSURES_V1 for s in _normalised(stmt)]
    assert actual == expected
    # One statement per entry: the runner executes them one by one.
    assert all(len(_normalised(stmt)) == 1 for stmt in DISCLOSURES_V1)


def test_version_3_matches_the_contract() -> None:
    # Iter 4 t26: method version 2's leads (ADR 0018).
    expected = _normalised(_contract_sql("`disclosures.db` version 3"))
    assert [s for stmt in DISCLOSURES_V3 for s in _normalised(stmt)] == expected
    assert all(len(_normalised(stmt)) == 1 for stmt in DISCLOSURES_V3)


def test_state_version_4_matches_the_contract() -> None:
    expected = _normalised(_contract_sql("`state.db` version 4"))
    assert [s for stmt in SCHEMA_V4 for s in _normalised(stmt)] == expected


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


def _dump(db: Path) -> list[tuple[str, str, str]]:
    conn = connect(db)
    try:
        rows = conn.execute("SELECT type, name, sql FROM sqlite_master ORDER BY name").fetchall()
        versions = conn.execute("SELECT version FROM schema_version").fetchall()
    finally:
        conn.close()
    return [*rows, *(("version", str(v[0]), "") for v in versions)]


def test_a_fresh_file_reaches_its_version_with_every_table_and_index(tmp_path: Path) -> None:
    db = tmp_path / "disclosures.db"
    assert apply_disclosures_migrations(db) == DISCLOSURES_SCHEMA_VERSION == 3
    assert _names(db, "table") == TABLES
    assert _names(db, "index") == INDEXES


def test_applying_twice_changes_nothing(tmp_path: Path) -> None:
    db = tmp_path / "disclosures.db"
    apply_disclosures_migrations(db)
    before = _dump(db)
    assert apply_disclosures_migrations(db) == DISCLOSURES_SCHEMA_VERSION
    assert _dump(db) == before


def test_every_version_up_to_the_current_one_is_defined() -> None:
    assert set(migrations.DISCLOSURES_MIGRATIONS) == set(
        range(1, DISCLOSURES_SCHEMA_VERSION + 1)
    )


def test_the_two_files_are_never_confused(tmp_path: Path) -> None:
    # ADR 0013: two files, two chains. A path swapped in the settings is refused, either way.
    state, disclosures = tmp_path / "state.db", tmp_path / "disclosures.db"
    apply_migrations(state)
    apply_disclosures_migrations(disclosures)
    with pytest.raises(SchemaVersionError, match=r"is not a disclosures\.db"):
        apply_disclosures_migrations(state)
    with pytest.raises(SchemaVersionError, match=r"is not a state\.db"):
        apply_migrations(disclosures)


def test_a_newer_file_is_refused(tmp_path: Path) -> None:
    db = tmp_path / "disclosures.db"
    apply_disclosures_migrations(db)
    conn = connect(db)
    try:
        with conn:
            conn.execute("INSERT INTO schema_version (version, applied_at) VALUES (4, 't')")
    finally:
        conn.close()
    with pytest.raises(SchemaVersionError, match=r"^disclosures\.db .*4 > supported 3"):
        apply_disclosures_migrations(db)


# ---------------------------------------------------------------- what the schema refuses
def _insert(conn: sqlite3.Connection, table: str, row: dict[str, Any]) -> None:
    columns = ", ".join(row)
    marks = ", ".join("?" for _ in row)
    with conn:
        conn.execute(f"INSERT INTO {table} ({columns}) VALUES ({marks})", tuple(row.values()))


# One row each table accepts. Every case below changes it in one way only, so a refusal can only
# come from that change.
GOOD: dict[str, dict[str, Any]] = {
    "collections": {"started_at": "t", "status": "RUNNING"},
    "checks": {
        "collection_id": 1,
        "source": "sec",
        "checked_at": "t",
        "outcome": "OK",
        "new_items": 0,
    },
    "filings": {
        "accession": "0000000001-26-000002",
        "issuer_cik": ISSUER,
        "form_type": "4",
        "filed_date": "2026-01-02",
        "first_seen_at": "t",
    },
    "purchases": {
        "accession": FILING,
        "line_no": 2,
        "owner_cik": INSIDER,
        "role": "DIRECTOR",
        "transaction_date": "2026-01-02",
        "shares": 100.0,
    },
    "trade_months": {"owner_cik": INSIDER, "year": 2026, "month": 1},
    "shares_outstanding": {
        "issuer_cik": ISSUER,
        "as_of": "2026-01-01",
        "shares": 1_000_000.0,
        "filed_date": "2026-01-08",
        "basis": "COVER",
        "fetched_at": "t",
    },
    "congressional_reports": {
        "doc_id": "HOUSE:00000002",
        "chamber": "HOUSE",
        "member": "Test Member",
        "disclosed_on": "2026-01-02",
        "first_seen_at": "t",
        "archive_path": "house/00000002.pdf",
        "readable": 1,
    },
    "congressional_trades": {
        "doc_id": REPORT,
        "line_no": 2,
        "asset": "Test Co",
        "side": "BUY",
        "size_bucket": "$1,001 - $15,000",
        "traded_on": "2026-01-01",
    },
    "insider_labels": {"owner_cik": INSIDER, "year": 2026, "method_version": 1, "label": "ROUTINE"},
    "purchase_exclusions": {
        "purchase_id": 1,
        "method_version": 1,
        "reason": "AMENDED",
        "decided_at": "t",
    },
    "signals": {
        "method_version": 1,
        "issuer_cik": ISSUER,
        "label": "OPPORTUNISTIC",
        "entry_session": "2026-01-05",
        "living": 1,
    },
    "signal_purchases": {"signal_id": 1, "purchase_id": 1},
    "verdicts": {
        "formed_at": "t",
        "method_version": 1,
        "line_id": 1,
        "scope": "ALL",
        "verdict": "WORKS",
        "unclassified": 0,
        "unpriced": 0,
    },
    "verdict_stats": {
        "verdict_id": 1,
        "label": "ROUTINE",
        "size_class": "ALL",
        "signals": 0,
        "purchases": 0,
        "early_exits": 0,
        "months": 0,
        "mean": 0.01,
        "margin": 0.02,
    },
    "verdict_exclusions": {"verdict_id": 1, "reason": "AMENDED", "purchases": 1},
    "verdict_leads": {
        "verdict_id": 1,
        "size_class": "ALL",
        "signals": 0,
        "control_signals": 0,
        "months": 0,
        "mean": -0.005,
        "margin": 0.01,
    },
}

@pytest.fixture
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    """A version-1 file with one valid row in every table something refers to."""
    db = tmp_path / "disclosures.db"
    apply_disclosures_migrations(db)
    c = connect(db)
    _insert(c, "collections", {"id": 1, "started_at": "t", "status": "RUNNING"})
    _insert(c, "issuers", {"cik": ISSUER, "name": "Test Co", "map_date": "2026-01-01"})
    _insert(c, "insiders", {"cik": INSIDER, "name": "Test Director"})
    _insert(c, "filings", {**GOOD["filings"], "accession": FILING})
    _insert(c, "purchases", {**GOOD["purchases"], "id": 1, "line_no": 1})
    _insert(c, "congressional_reports", {**GOOD["congressional_reports"], "doc_id": REPORT})
    _insert(c, "signals", {**GOOD["signals"], "id": 1, "entry_session": "2026-01-02"})
    _insert(c, "lines", {"id": 1, "threshold": 0.0025, "recorded_at": "t", "recorded_by": "test"})
    _insert(c, "verdicts", {**GOOD["verdicts"], "id": 1})
    _insert(c, "congressional_trades", {**GOOD["congressional_trades"], "line_no": 1})
    yield c
    c.close()


# (table, the one change, the constraint that must refuse it, why). The first six are the ones the
# data-model audit lists; the rest are every other CHECK and foreign key in version 1. Matching the
# constraint's kind keeps a case from passing on another refusal — a missing parent row, say.
FK = "FOREIGN KEY constraint failed"
CHECK = "CHECK constraint failed"
REFUSED: list[tuple[str, dict[str, Any], str, str]] = [
    ("checks", {"outcome": "FAILED", "new_items": None}, CHECK, "a failed check without a reason"),
    ("checks", {"new_items": None}, CHECK, "an OK check without a count"),
    ("verdicts", {"line_id": None}, CHECK, "a verdict without a line"),
    ("verdict_stats", {"margin": None}, CHECK, "a mean without a margin"),
    ("signals", {"outcome": 0.01, "excluded_reason": "NO_PRICE"}, CHECK, "scored and excluded"),
    ("purchases", {"accession": "9999999999-26-000001"}, FK, "a purchase for an unknown filing"),
    ("collections", {"status": "DONE"}, CHECK, "an unknown collection status"),
    ("checks", {"collection_id": 999}, FK, "a check for an unknown collection"),
    ("checks", {"outcome": "MAYBE", "reason": "x", "new_items": None}, CHECK, "an unknown outcome"),
    ("checks", {"reason": "x"}, CHECK, "an OK check with a reason"),
    ("checks", {"outcome": "OFF", "reason": "x"}, CHECK, "a switched-off check with a count"),
    ("filings", {"issuer_cik": UNKNOWN}, FK, "a filing for an unknown company"),
    ("filings", {"form_type": "5"}, CHECK, "a form other than 4 or 4/A"),
    ("purchases", {"owner_cik": UNKNOWN}, FK, "a purchase by an unknown insider"),
    ("purchases", {"role": "TEN_PERCENT_OWNER"}, CHECK, "an owner who is neither director nor officer"),
    ("purchases", {"held_in_paper": 2}, CHECK, "a held mark that is not 0 or 1"),
    ("trade_months", {"owner_cik": UNKNOWN}, FK, "a trading month of an unknown insider"),
    ("trade_months", {"month": 13}, CHECK, "month 13"),
    ("trade_months", {"month": 0}, CHECK, "month 0"),
    ("shares_outstanding", {"issuer_cik": UNKNOWN}, FK, "shares of an unknown company"),
    ("shares_outstanding", {"shares": 0.0}, CHECK, "no shares"),
    ("shares_outstanding", {"basis": "PROXY"}, CHECK, "a count from neither cover nor balance"),
    ("congressional_reports", {"chamber": "JOINT"}, CHECK, "a third chamber"),
    ("congressional_reports", {"readable": 2}, CHECK, "a readable mark that is not 0 or 1"),
    ("congressional_trades", {"doc_id": "HOUSE:99999999"}, FK, "a trade of an unknown report"),
    ("insider_labels", {"owner_cik": UNKNOWN}, FK, "a label for an unknown insider"),
    ("insider_labels", {"label": "STRONG"}, CHECK, "an unknown label"),
    ("purchase_exclusions", {"purchase_id": 999}, FK, "an exclusion of an unknown purchase"),
    ("signals", {"issuer_cik": UNKNOWN}, FK, "a signal for an unknown company"),
    ("signals", {"label": "UNCLASSIFIED"}, CHECK, "an unclassified signal, which is never priced"),
    ("signals", {"living": 2}, CHECK, "a living mark that is not 0 or 1"),
    ("signals", {"size_class": "MID"}, CHECK, "a third size class"),
    ("signals", {"early_exit": 2}, CHECK, "an early-exit mark that is not 0 or 1"),
    ("signal_purchases", {"signal_id": 999}, FK, "an unknown signal"),
    ("signal_purchases", {"purchase_id": 999}, FK, "an unknown purchase"),
    ("verdicts", {"line_id": 999}, FK, "a verdict for an unknown line"),
    ("verdicts", {"verdict": None}, CHECK, "a line without a verdict"),
    ("verdicts", {"scope": "SOME"}, CHECK, "an unknown scope"),
    ("verdicts", {"verdict": "MAYBE"}, CHECK, "an unknown verdict"),
    ("verdict_stats", {"verdict_id": 999}, FK, "stats for an unknown verdict"),
    ("verdict_stats", {"label": "UNCLASSIFIED"}, CHECK, "stats for unclassified purchases"),
    ("verdict_stats", {"size_class": "MID"}, CHECK, "a third size class"),
    ("verdict_stats", {"mean": None}, CHECK, "a margin without a mean"),
    ("verdict_exclusions", {"verdict_id": 999}, FK, "exclusions of an unknown verdict"),
    ("verdict_leads", {"verdict_id": 999}, FK, "a lead of an unknown verdict"),
    ("verdict_leads", {"size_class": "MID"}, CHECK, "a lead in a third size class"),
    ("verdict_leads", {"margin": None}, CHECK, "a lead without a margin"),
    ("verdict_leads", {"mean": None}, CHECK, "a margin without a lead"),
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


def test_a_verdict_and_its_stats_may_have_no_line_and_no_average(conn: sqlite3.Connection) -> None:
    # PRD AC-02 as amended: no line means no verdict, and no averages — but the counts are kept.
    _insert(conn, "verdicts", {**GOOD["verdicts"], "id": 2, "line_id": None, "verdict": None})
    _insert(
        conn, "verdict_stats", {**GOOD["verdict_stats"], "verdict_id": 2, "mean": None, "margin": None}
    )


@pytest.mark.parametrize(
    ("table", "row"),
    [
        ("purchases", {**GOOD["purchases"], "line_no": 1}),
        ("congressional_trades", {**GOOD["congressional_trades"], "line_no": 1}),
        ("signals", {**GOOD["signals"], "entry_session": "2026-01-02"}),
    ],
    ids=["a filing's line twice", "a report's line twice", "one signal twice"],
)
def test_a_source_key_is_stored_once(
    conn: sqlite3.Connection, table: str, row: dict[str, Any]
) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        _insert(conn, table, row)
