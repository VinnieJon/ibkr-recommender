"""The SEC's bulk files, read one company at a time (candidates t04; sad.md §4, §8, §11 R3).

Runs on real entries cut from the files of 2026-10-24 (tests/fixtures/candidates/README.md), packed
here into zips of the tests' own, so the reader is tested on a zip as the SEC writes one: deflated,
with a paged entry beside the companies', and — like the real submissions.zip, which holds about a
million entries — with the zip64 records a zip of more than 65,535 entries needs.
"""

from __future__ import annotations

import json
import struct
import zipfile
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from trading_agent.candidates.figures import CONCEPTS
from trading_agent.sec import bulk_facts
from trading_agent.sec.bulk_facts import BulkArchive, BulkUnreadable

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "candidates"
ITW, MPWR, HBAN = "0000049826", "0001280452", "0000049196"
NOT_THERE = "0000000001"


def entry(kind: str, cik: str) -> bytes:
    return (FIXTURES / kind / f"CIK{cik}.json").read_bytes()


def document(kind: str, cik: str) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(entry(kind, cik))
    return loaded


MakeZip = Callable[..., Path]


@pytest.fixture
def make_zip(tmp_path: Path) -> MakeZip:
    """A zip of named entries, deflated unless told otherwise."""

    def _make(
        entries: dict[str, bytes],
        name: str = "bulk.zip",
        method: int = zipfile.ZIP_DEFLATED,
    ) -> Path:
        path = tmp_path / name
        with zipfile.ZipFile(path, "w", compression=method) as archive:
            for member, body in entries.items():
                archive.writestr(member, body)
        return path

    return _make


@pytest.fixture
def facts_zip(make_zip: MakeZip) -> Path:
    return make_zip(
        {f"CIK{cik}.json": entry("companyfacts", cik) for cik in (ITW, MPWR)}, "companyfacts.zip"
    )


@pytest.fixture
def submissions_zip(make_zip: MakeZip) -> Path:
    entries = {f"CIK{cik}.json": entry("submissions", cik) for cik in (ITW, HBAN)}
    # An older page of a filer's filings: in the real file beside each busy filer, never read here.
    entries[f"CIK{ITW}-submissions-001.json"] = b'{"accessionNumber": []}'
    return make_zip(entries, "submissions.zip")


# --- the addresses --------------------------------------------------------------------------------


def test_the_two_files_and_a_10k_have_the_secs_addresses() -> None:
    assert bulk_facts.FACTS_URL == (
        "https://www.sec.gov/Archives/edgar/daily-index/xbrl/companyfacts.zip"
    )
    assert bulk_facts.SUBMISSIONS_URL == (
        "https://www.sec.gov/Archives/edgar/daily-index/bulkdata/submissions.zip"
    )
    assert bulk_facts.document_url(ITW, "0000049826-26-000008", "itw-20251231.htm") == (
        "https://www.sec.gov/Archives/edgar/data/49826/000004982626000008/itw-20251231.htm"
    )


# --- reading a company ----------------------------------------------------------------------------


def test_a_companys_facts_are_read_from_its_entry(facts_zip: Path) -> None:
    with BulkArchive(facts_zip) as archive:
        got = bulk_facts.facts(archive, ITW)
    assert got is not None
    assert (got.cik, got.name) == (ITW, "ILLINOIS TOOL WORKS INC")
    revenue = got.of("us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax", "USD")
    fy2025 = [f for f in revenue if f.start == date(2025, 1, 1) and f.end == date(2025, 12, 31)]
    assert [(f.val, f.accn, f.form, f.filed, f.fy, f.fp) for f in fy2025] == [
        (16044000000.0, "0000049826-26-000008", "10-K", date(2026, 2, 13), 2025, "FY")
    ]
    # A value at one date has no start.
    (count,) = [
        f
        for f in got.of("dei:EntityCommonStockSharesOutstanding", "shares")
        if f.accn == "0000049826-26-000008"
    ]
    assert (count.start, count.val) == (None, 288200000.0)
    # A concept the company never reported, or a unit it never reported it in, gives nothing.
    assert got.of("us-gaap:NetIncomeLoss", "USD") == ()
    assert got.of("us-gaap:ProfitLoss", "EUR") == ()


def test_only_the_concepts_asked_for_are_read(facts_zip: Path) -> None:
    with BulkArchive(facts_zip) as archive:
        some = bulk_facts.facts(archive, ITW, {"us-gaap:ProfitLoss"})
        figures = bulk_facts.facts(archive, ITW, CONCEPTS)
    assert some is not None and figures is not None
    assert set(some.concepts) == {"us-gaap:ProfitLoss"}
    assert "dei:EntityCommonStockSharesOutstanding" in figures.concepts


def test_a_filers_submissions_are_read_as_rows(submissions_zip: Path) -> None:
    with BulkArchive(submissions_zip) as archive:
        got = bulk_facts.submissions(archive, ITW)
        bank = bulk_facts.submissions(archive, HBAN)
    assert got is not None and bank is not None
    assert (got.name, got.entity_type, got.sic, got.fiscal_year_end) == (
        "ILLINOIS TOOL WORKS INC",
        "operating",
        3560,
        "1231",
    )
    assert (got.tickers, got.exchanges) == (("ITW",), ("NYSE",))
    annual = next(f for f in got.filings if f.form == "10-K")
    assert annual == bulk_facts.Filing(
        accession="0000049826-26-000008",
        form="10-K",
        filed=date(2026, 2, 13),
        report_date=date(2025, 12, 31),
        items=(),
        primary_document="itw-20251231.htm",
    )
    # An 8-K's items, one per number; newest first, as the SEC lists them.
    eight_k = [f for f in got.filings if f.form == "8-K"]
    assert all(f.items for f in eight_k) and all(f.report_date is not None for f in eight_k)
    assert [f.filed for f in got.filings] == sorted((f.filed for f in got.filings), reverse=True)
    assert (bank.sic, bank.sic_description) == (6021, "National Commercial Banks")


def test_a_company_with_no_entry_has_no_facts_and_no_submissions(
    facts_zip: Path, submissions_zip: Path
) -> None:
    with BulkArchive(facts_zip) as facts, BulkArchive(submissions_zip) as filers:
        assert bulk_facts.facts(facts, NOT_THERE) is None
        assert bulk_facts.submissions(filers, NOT_THERE) is None
        # One past the last entry and one before the first are as missing.
        assert facts.read("9999999999") is None
        assert facts.read("0000000000") is None


def test_only_the_companies_own_entries_are_indexed(submissions_zip: Path) -> None:
    with BulkArchive(submissions_zip) as archive:
        assert len(archive) == 2
        assert list(archive.ciks()) == [HBAN, ITW]


def test_an_entry_is_read_whatever_the_order_and_packing_of_the_zip(make_zip: MakeZip) -> None:
    # Stored, and written out of CIK order: the index sorts what the SEC writes in order.
    stored = make_zip(
        {f"CIK{cik}.json": entry("companyfacts", cik) for cik in (MPWR, ITW)},
        method=zipfile.ZIP_STORED,
    )
    with BulkArchive(stored) as archive:
        assert list(archive.ciks()) == [ITW, MPWR]
        assert archive.read(MPWR) == entry("companyfacts", MPWR)


def test_a_zip64_directory_is_read(make_zip: MakeZip, monkeypatch: pytest.MonkeyPatch) -> None:
    # A zip of more than 65,535 entries, as submissions.zip is, ends in zip64 records and writes the
    # full marks in its plain ones; sizes and offsets past 4 GB are in each entry's zip64 extra.
    monkeypatch.setattr(zipfile, "ZIP64_LIMIT", 0)
    monkeypatch.setattr(zipfile, "ZIP_FILECOUNT_LIMIT", 1)
    path = make_zip({f"CIK{cik}.json": entry("companyfacts", cik) for cik in (ITW, MPWR)})
    monkeypatch.undo()
    raw = bytearray(path.read_bytes())
    end = raw.rfind(b"PK\x05\x06")
    # Entries, size and offset as a zip past the plain limits writes them: the real ones are in the
    # zip64 record only.
    struct.pack_into("<HHII", raw, end + 8, 0xFFFF, 0xFFFF, 0xFFFFFFFF, 0xFFFFFFFF)
    path.write_bytes(raw)
    with BulkArchive(path) as archive:
        assert len(archive) == 2
        assert archive.read(ITW) == entry("companyfacts", ITW)


# --- what is refused ------------------------------------------------------------------------------


def test_a_file_that_is_not_a_zip_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "companyfacts.zip"
    path.write_bytes(b"<html>Request Rate Threshold Exceeded</html>")
    with pytest.raises(BulkUnreadable, match="not a zip"):
        BulkArchive(path)


def test_a_zip_cut_short_is_refused(facts_zip: Path) -> None:
    raw = facts_zip.read_bytes()
    facts_zip.write_bytes(raw[: len(raw) // 2])
    with pytest.raises(BulkUnreadable):
        BulkArchive(facts_zip)


def test_an_entry_that_fails_its_checksum_is_refused(make_zip: MakeZip) -> None:
    path = make_zip({f"CIK{ITW}.json": entry("companyfacts", ITW)}, method=zipfile.ZIP_STORED)
    raw = bytearray(path.read_bytes())
    at = raw.index(b'"entityName"')
    raw[at + 1] ^= 0x20
    path.write_bytes(raw)
    with BulkArchive(path) as archive, pytest.raises(BulkUnreadable, match="checksum"):
        archive.read(ITW)


def test_an_entry_that_does_not_inflate_is_refused(make_zip: MakeZip) -> None:
    path = make_zip({f"CIK{ITW}.json": entry("companyfacts", ITW)})
    raw = bytearray(path.read_bytes())
    # The first bytes of the deflated data, after the 30-byte local header and the name.
    data = 30 + len(f"CIK{ITW}.json")
    raw[data : data + 8] = b"\xff" * 8
    path.write_bytes(raw)
    with BulkArchive(path) as archive, pytest.raises(BulkUnreadable, match="inflate"):
        archive.read(ITW)


@pytest.mark.parametrize(
    ("field", "value", "why"),
    [
        # The general-purpose flags, bit 0: encrypted.
        (8, struct.pack("<H", 1), "encrypted"),
        # The method: 12 is bzip2, which the SEC does not use.
        (10, struct.pack("<H", 12), "method 12"),
    ],
)
def test_an_entry_packed_otherwise_is_refused(
    make_zip: MakeZip, field: int, value: bytes, why: str
) -> None:
    path = make_zip({f"CIK{ITW}.json": entry("companyfacts", ITW)})
    raw = bytearray(path.read_bytes())
    directory = raw.index(b"PK\x01\x02")
    raw[directory + field : directory + field + 2] = value
    path.write_bytes(raw)
    with pytest.raises(BulkUnreadable, match=why):
        with BulkArchive(path) as archive:
            archive.read(ITW)


# Where a field sits in a central-directory entry and in the end-of-directory record.
_PACKED, _UNPACKED, _LOCAL = 20, 24, 42
_COUNT, _OFFSET = 10, 16


def _edited(path: Path, at: str, field: int, fmt: str, value: int | Callable[[int], int]) -> None:
    raw = bytearray(path.read_bytes())
    start = raw.index(b"PK\x01\x02") if at == "entry" else raw.rfind(b"PK\x05\x06")
    old = struct.unpack_from(fmt, raw, start + field)[0]
    struct.pack_into(fmt, raw, start + field, value(old) if callable(value) else value)
    path.write_bytes(raw)


@pytest.mark.parametrize(
    ("method", "at", "field", "fmt", "value", "why"),
    [
        # The directory points one byte past the entry's local header.
        (zipfile.ZIP_STORED, "entry", _LOCAL, "<I", lambda v: v + 1, "no local header"),
        # More packed bytes than the file holds.
        (zipfile.ZIP_STORED, "entry", _PACKED, "<I", 10**9, "cut short"),
        # A deflated entry with its end left off.
        (zipfile.ZIP_DEFLATED, "entry", _PACKED, "<I", lambda v: v // 2, "to its end"),
        # A stored entry one byte longer than it declares.
        (zipfile.ZIP_STORED, "entry", _UNPACKED, "<I", lambda v: v - 1, "not the"),
    ],
)
def test_an_entry_not_where_or_as_the_directory_says_is_refused(
    make_zip: MakeZip,
    method: int,
    at: str,
    field: int,
    fmt: str,
    value: int | Callable[[int], int],
    why: str,
) -> None:
    path = make_zip({f"CIK{ITW}.json": entry("companyfacts", ITW)}, method=method)
    _edited(path, at, field, fmt, value)
    with BulkArchive(path) as archive, pytest.raises(BulkUnreadable, match=why):
        archive.read(ITW)


@pytest.mark.parametrize(
    ("at", "field", "fmt", "value", "why"),
    [
        ("end", _COUNT, "<H", lambda v: v + 1, "not the 3 it declares"),
        ("end", _OFFSET, "<I", lambda v: v + 1, "not an entry"),
        ("end", 12, "<I", lambda v: v - 1, "ends inside an entry"),
        ("end", _OFFSET, "<I", 10**8, "cut short"),
        # Full marks with no zip64 records behind them.
        ("end", _COUNT, "<H", 0xFFFF, "no locator"),
        # An entry's size at its full mark with no zip64 extra field to give the real one.
        ("entry", _PACKED, "<I", 0xFFFFFFFF, "no zip64 extra field"),
    ],
)
def test_a_directory_not_as_a_zip_writes_one_is_refused(
    make_zip: MakeZip, at: str, field: int, fmt: str, value: int | Callable[[int], int], why: str
) -> None:
    path = make_zip({f"CIK{cik}.json": entry("companyfacts", cik) for cik in (ITW, MPWR)})
    _edited(path, at, field, fmt, value)
    with pytest.raises(BulkUnreadable, match=why):
        BulkArchive(path)


def test_an_entry_far_larger_than_any_company_is_refused(
    facts_zip: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bulk_facts, "_MAX_ENTRY_BYTES", 1000)
    with BulkArchive(facts_zip) as archive, pytest.raises(BulkUnreadable, match="unpacks to"):
        archive.read(ITW)


def test_two_entries_for_one_company_are_refused(make_zip: MakeZip) -> None:
    path = make_zip({f"CIK{ITW}.json": b"{}", f"CIK{MPWR}.json": b"{}"})
    raw = path.read_bytes().replace(f"CIK{MPWR}".encode(), f"CIK{ITW}".encode())
    path.write_bytes(raw)
    with pytest.raises(BulkUnreadable, match="two entries"):
        BulkArchive(path)


def _without(found: dict[str, Any], *keys: str) -> dict[str, Any]:
    return {k: v for k, v in found.items() if k not in keys}


def _first_fact(found: dict[str, Any], **changes: Any) -> dict[str, Any]:
    facts = found["facts"]["us-gaap"]["ProfitLoss"]["units"]["USD"]
    facts[0] = {k: v for k, v in (facts[0] | changes).items() if v is not ...}
    return found


@pytest.mark.parametrize(
    ("change", "why"),
    [
        (lambda d: _first_fact(d, val="3066000000"), "not a number"),
        (lambda d: _first_fact(d, val=True), "not a number"),
        (lambda d: _first_fact(d, val=float("nan")), "not a finite number"),
        (lambda d: _first_fact(d, filed=...), "filed"),
        (lambda d: _first_fact(d, end=20251231), "not a date"),
        (lambda d: _first_fact(d, accn="49826-26-8"), "accn"),
        (lambda d: d | {"cik": 1750}, "for CIK 1750"),
        (lambda d: _without(d, "entityName"), "entityName"),
        (lambda d: d | {"facts": []}, "AttributeError"),
    ],
)
def test_a_facts_entry_of_an_unexpected_shape_is_refused(
    change: Callable[[dict[str, Any]], dict[str, Any]], why: str
) -> None:
    body = json.dumps(change(document("companyfacts", ITW))).encode()
    with pytest.raises(BulkUnreadable, match=why):
        bulk_facts.read_facts(body, ITW, CONCEPTS)


def test_a_facts_entry_that_is_not_json_is_refused() -> None:
    with pytest.raises(BulkUnreadable, match=f"CIK {ITW}"):
        bulk_facts.read_facts(b"<html>maintenance</html>", ITW)


def _recent(found: dict[str, Any], **changes: Any) -> dict[str, Any]:
    found["filings"]["recent"] |= changes
    return found


@pytest.mark.parametrize(
    ("change", "why"),
    [
        (lambda d: _recent(d, form=d["filings"]["recent"]["form"][1:]), "differ in length"),
        (lambda d: _recent(d, filingDate=[20260213] * len(d["filings"]["recent"]["form"])), "str"),
        (
            lambda d: _recent(d, accessionNumber=["x"] * len(d["filings"]["recent"]["form"])),
            "accession",
        ),
        (lambda d: d | {"sic": "35x0"}, "invalid literal"),
        (lambda d: d | {"cik": "0000000002"}, "for CIK"),
        (lambda d: _without(d, "entityType"), "entityType"),
        (lambda d: d | {"tickers": "ITW"}, "tickers"),
    ],
)
def test_a_submissions_entry_of_an_unexpected_shape_is_refused(
    change: Callable[[dict[str, Any]], dict[str, Any]], why: str
) -> None:
    body = json.dumps(change(document("submissions", ITW))).encode()
    with pytest.raises(BulkUnreadable, match=why):
        bulk_facts.read_submissions(body, ITW)


@pytest.mark.parametrize("sic", ["", "0000"])
def test_a_blank_or_zero_sic_is_none_and_fields_the_sec_adds_are_ignored(sic: str) -> None:
    # '0000' is what some funds carry; a field the SEC adds says nothing about those read here.
    found = document("submissions", ITW) | {"sic": sic, "sicDescription": "", "ownerOrg": "06"}
    got = bulk_facts.read_submissions(json.dumps(found).encode(), ITW)
    assert (got.sic, got.sic_description, got.name) == (None, None, "ILLINOIS TOOL WORKS INC")
