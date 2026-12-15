"""The SEC's two nightly bulk files, read one company at a time (candidates t04; sad.md §4, §8;
research.md §2).

- ``companyfacts.zip``: one entry per company, ``CIK##########.json``, every fact the company
  tagged in the standard taxonomies, each with its period, value and the filing it came from
  (accession, form, filed date). About 20,500 entries, 1.4 GB.
- ``submissions.zip``: one entry per filer, ``CIK##########.json``, the company's SIC, entity type,
  tickers and its recent filings as parallel arrays. Older filings are paged into further entries
  (``CIK##########-submissions-001.json``); they are never read here. The SEC's ``recent`` holds at
  least the last year of filings, which is all the warning signs need (PRD AC-05). About a million
  entries, 1.6 GB.

The files are downloaded elsewhere (t03's ``Fetcher.download``, wired by t11); this module takes the
local path. Neither file is held in memory: :class:`BulkArchive` reads the zip's central directory
once into a compact index of the company entries, and then one entry at a time. The standard
library's ``zipfile`` is not used, because it keeps an object per entry: opening
``submissions.zip`` with it peaks at about 820 MB, over the selection's 768 MB cap (sad.md §7). The
index keeps six numbers per company entry in flat arrays instead: the process peaked at 190 MB
building it for the real file of 2026-10-24, in two seconds (t04's findings).

A company with no entry has no facts, or no submissions: ``None``, not an error. An entry that is
not what the SEC publishes — not JSON, another company's, a required field missing or of the wrong
type, arrays of unequal length — is refused whole (:class:`BulkUnreadable`), so a selection fails
rather than half-reads a company (sad.md §11 R3). Fields the models do not name are ignored: the SEC
adds descriptive fields from time to time, and one it adds says nothing about the ones read here.
"""

from __future__ import annotations

import json
import math
import re
import struct
import zlib
from array import array
from bisect import bisect_left
from collections.abc import Collection, Iterator
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from types import TracebackType
from typing import Annotated, Any, BinaryIO, Final

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError, model_validator

from trading_agent.sec.edgar import ARCHIVES, folder
from trading_agent.sec.filing import why

FACTS_URL: Final = f"{ARCHIVES}/edgar/daily-index/xbrl/companyfacts.zip"
SUBMISSIONS_URL: Final = f"{ARCHIVES}/edgar/daily-index/bulkdata/submissions.zip"

ACCESSION: Final = r"^\d{10}-\d{2}-\d{6}$"
_CIK: Final = r"^\d{10}$"
# A company's own entry; the paged older filings and anything else the zip holds are not indexed.
_ENTRY: Final = re.compile(rb"CIK(\d{10})\.json")
# The largest entry of either file was under 10 MB on 2026-10-24; far more is not a company.
_MAX_ENTRY_BYTES: Final = 200_000_000
_CHUNK: Final = 1 << 20

_END_OF_DIRECTORY: Final = 0x06054B50
_ZIP64_LOCATOR: Final = 0x07064B50
_ZIP64_END: Final = 0x06064B50
_DIRECTORY_ENTRY: Final = 0x02014B50
_LOCAL_HEADER: Final = 0x04034B50
_EOCD = struct.Struct("<IHHHHIIH")
_LOCATOR = struct.Struct("<IIQI")
_EOCD64 = struct.Struct("<IQHHIIQQQQ")
_ENTRY_HEADER = struct.Struct("<IHHHHHHIIIHHHHHII")
_LOCAL = struct.Struct("<IHHHHHIIIHH")
_STORED, _DEFLATED = 0, 8
_FULL16, _FULL32 = 0xFFFF, 0xFFFFFFFF
_ZIP64_EXTRA: Final = 0x0001


class BulkUnreadable(Exception):
    """A bulk file, or one company's entry in it, is not what the SEC publishes."""


def document_url(cik: str, accession: str, primary_document: str) -> str:
    """A filing's main document: a 10-K's, for the row's link (PRD AC-06) and its text (t08)."""
    return f"{folder(cik, accession)}/{primary_document}"


# --- the models -----------------------------------------------------------------------------------


def _iso_date(value: object) -> object:
    # Only the SEC's own 'YYYY-MM-DD'; pydantic would otherwise read a number as a timestamp.
    if isinstance(value, str):
        return date.fromisoformat(value)
    if isinstance(value, date):
        return value
    raise ValueError(f"not a date: {value!r}")


def _number(value: object) -> object:
    # A JSON number, never a boolean (true would read as 1) nor text, nor an infinite one.
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"not a number: {value!r}")
    if not math.isfinite(value):
        raise ValueError(f"not a finite number: {value!r}")
    return value


IsoDate = Annotated[date, BeforeValidator(_iso_date)]
Number = Annotated[float, BeforeValidator(_number)]


class Fact(BaseModel):
    """One value a filing reported for one period, as ``companyfacts`` gives it.

    ``start`` is absent for a value at one date (a balance sheet's), present for one over a span
    (an income statement's, a cash flow's). ``fy`` and ``fp`` are the fiscal year and period of the
    *filing*, not of the value: a 10-K's comparatives carry the 10-K's own year.
    """

    model_config = ConfigDict(frozen=True)

    start: IsoDate | None = None
    end: IsoDate
    val: Number
    accn: str = Field(pattern=ACCESSION)
    fy: int | None = None
    fp: str | None = None
    form: str
    filed: IsoDate
    frame: str | None = None


class CompanyFacts(BaseModel):
    """One company's facts, by concept (``us-gaap:Revenues``) and unit (``USD``, ``shares``)."""

    model_config = ConfigDict(frozen=True)

    cik: str = Field(pattern=_CIK)
    name: str
    concepts: dict[str, dict[str, tuple[Fact, ...]]]

    def of(self, concept: str, unit: str) -> tuple[Fact, ...]:
        """The concept's facts in one unit; none when the company never reported it so."""
        return self.concepts.get(concept, {}).get(unit, ())


class Filing(BaseModel):
    """One of a company's recent filings, a row of the SEC's parallel arrays."""

    model_config = ConfigDict(frozen=True)

    accession: str = Field(pattern=ACCESSION)
    form: str
    filed: IsoDate
    # The period the filing reports on; none for most 8-Ks and every form without a period.
    report_date: IsoDate | None
    # An 8-K's items, '4.02' among them; none for other forms.
    items: tuple[str, ...]
    primary_document: str


class Submissions(BaseModel):
    """What the SEC knows of one filer, and its recent filings, newest first as the SEC lists
    them."""

    model_config = ConfigDict(frozen=True)

    cik: str = Field(pattern=_CIK)
    name: str
    # 'operating' for a company; 'other' for most foreign filers and new registrants;
    # 'investment' for a fund.
    entity_type: str
    # None when the SEC gives the filer no industry code: blank, or '0000' as some funds carry.
    sic: int | None = Field(ge=1, le=9999)
    sic_description: str | None
    tickers: tuple[str, ...]
    exchanges: tuple[str | None, ...]
    # 'MMDD'; none for a filer that gives none.
    fiscal_year_end: str | None
    filings: tuple[Filing, ...]


class _Recent(BaseModel):
    """The SEC's ``filings.recent``: one array per field, one place per filing."""

    accessionNumber: list[str]
    form: list[str]
    filingDate: list[str]
    reportDate: list[str]
    items: list[str]
    primaryDocument: list[str]

    @model_validator(mode="after")
    def _aligned(self) -> _Recent:
        lengths = {len(v) for v in self.__dict__.values()}
        if len(lengths) > 1:
            raise ValueError(f"the recent filings' arrays differ in length: {sorted(lengths)}")
        return self


# --- reading one entry ----------------------------------------------------------------------------


def read_facts(body: bytes, cik: str, concepts: Collection[str] | None = None) -> CompanyFacts:
    """One company's facts entry. With ``concepts`` (``us-gaap:Revenues``), only those are read and
    checked, which spares the many a company tags and the figures never use."""
    try:
        document = json.loads(body)
        _same_company(document["cik"], cik)
        kept: dict[str, dict[str, Any]] = {}
        for taxonomy, named in document["facts"].items():
            for concept, body_of in named.items():
                key = f"{taxonomy}:{concept}"
                if concepts is None or key in concepts:
                    kept[key] = body_of["units"]
        return CompanyFacts(cik=cik, name=document["entityName"], concepts=kept)
    except (ValueError, KeyError, TypeError, AttributeError, ValidationError) as exc:
        raise BulkUnreadable(f"the facts of CIK {cik}: {_reason(exc)}") from exc


def read_submissions(body: bytes, cik: str) -> Submissions:
    """One filer's submissions entry, its recent filings as rows."""
    try:
        document = json.loads(body)
        _same_company(document["cik"], cik)
        recent = _Recent.model_validate(document["filings"]["recent"])
        # Blank, or '0000' as some funds carry: no industry code either way.
        sic = int(document["sic"]) if document["sic"] else 0
        fiscal_year_end = document["fiscalYearEnd"]
        return Submissions(
            cik=cik,
            name=document["name"],
            entity_type=document["entityType"],
            sic=sic or None,
            sic_description=document["sicDescription"] or None,
            tickers=document["tickers"],
            exchanges=document["exchanges"],
            fiscal_year_end=fiscal_year_end or None,
            filings=tuple(
                Filing(
                    accession=accession,
                    form=form,
                    filed=filed,
                    report_date=report or None,
                    items=tuple(i.strip() for i in items.split(",") if i.strip()),
                    primary_document=document_name,
                )
                for accession, form, filed, report, items, document_name in zip(
                    recent.accessionNumber,
                    recent.form,
                    recent.filingDate,
                    recent.reportDate,
                    recent.items,
                    recent.primaryDocument,
                    strict=True,
                )
            ),
        )
    except (ValueError, KeyError, TypeError, AttributeError, ValidationError) as exc:
        raise BulkUnreadable(f"the submissions of CIK {cik}: {_reason(exc)}") from exc


def _reason(exc: BaseException) -> str:
    """Why an entry was refused: for a model's refusal, the first field it refused and why, where
    pydantic's own first line names only the model."""
    if isinstance(exc, ValidationError) and exc.errors():
        first = exc.errors()[0]
        where = ".".join(str(part) for part in first["loc"])
        return f"{where}: {first['msg']}" if where else first["msg"]
    return why(exc)


def _same_company(found: object, cik: str) -> None:
    # The facts write the CIK as a number, the submissions as ten digits; either way it must be the
    # one asked for.
    if isinstance(found, bool) or not isinstance(found, int | str) or int(found) != int(cik):
        raise ValueError(f"the entry is for CIK {found!r}")


def facts(
    archive: BulkArchive, cik: str, concepts: Collection[str] | None = None
) -> CompanyFacts | None:
    """The company's facts from ``companyfacts.zip``; ``None`` when it has none."""
    body = archive.read(cik)
    return None if body is None else read_facts(body, cik, concepts)


def submissions(archive: BulkArchive, cik: str) -> Submissions | None:
    """The filer's submissions from ``submissions.zip``; ``None`` when the SEC has none."""
    body = archive.read(cik)
    return None if body is None else read_submissions(body, cik)


# --- the zip --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Index:
    """Where each company's entry sits, sorted by CIK for a binary search."""

    ciks: array[int]
    offsets: array[int]
    compressed: array[int]
    sizes: array[int]
    crcs: array[int]
    methods: array[int]


class BulkArchive:
    """One bulk zip at ``path``: its index read once, its company entries read one at a time.

    Use it as a context manager, or call :meth:`close`.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self._file: BinaryIO = path.open("rb")
        try:
            self._index = _read_index(self._file)
        except BaseException:
            self._file.close()
            raise

    def __enter__(self) -> BulkArchive:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        self._file.close()

    def __len__(self) -> int:
        """How many company entries the zip holds."""
        return len(self._index.ciks)

    def ciks(self) -> Iterator[str]:
        """Every company with an entry, in CIK order."""
        return (f"{cik:010d}" for cik in self._index.ciks)

    def read(self, cik: str) -> bytes | None:
        """The company's entry, unpacked; ``None`` when the zip has none for it."""
        index = self._index
        key = int(cik)
        at = bisect_left(index.ciks, key)
        if at == len(index.ciks) or index.ciks[at] != key:
            return None
        name = f"CIK{key:010d}.json"
        size, packed = index.sizes[at], index.compressed[at]
        if size > _MAX_ENTRY_BYTES:
            raise BulkUnreadable(f"{name} unpacks to {size} bytes")
        self._file.seek(index.offsets[at])
        header = self._file.read(_LOCAL.size)
        if len(header) != _LOCAL.size or _LOCAL.unpack(header)[0] != _LOCAL_HEADER:
            raise BulkUnreadable(f"{name}: no local header where the directory points")
        name_length, extra_length = _LOCAL.unpack(header)[9:11]
        self._file.seek(index.offsets[at] + _LOCAL.size + name_length + extra_length)
        data = self._file.read(packed)
        if len(data) != packed:
            raise BulkUnreadable(f"{name} is cut short: {len(data)} of {packed} bytes")
        body = _unpack(name, data, index.methods[at], size)
        if zlib.crc32(body) != index.crcs[at]:
            raise BulkUnreadable(f"{name} fails its checksum")
        return body


def _unpack(name: str, data: bytes, method: int, size: int) -> bytes:
    if method == _STORED:
        body = data
    elif method == _DEFLATED:
        inflater = zlib.decompressobj(-zlib.MAX_WBITS)
        try:
            body = inflater.decompress(data, size + 1)
        except zlib.error as exc:
            raise BulkUnreadable(f"{name} does not inflate: {exc}") from exc
        if not inflater.eof:
            raise BulkUnreadable(f"{name} does not inflate to its end")
    else:
        raise BulkUnreadable(f"{name} is packed by method {method}, neither stored nor deflated")
    if len(body) != size:
        raise BulkUnreadable(f"{name} unpacks to {len(body)} bytes, not the {size} it declares")
    return body


def _read_index(file: BinaryIO) -> _Index:
    count, size, offset = _directory(file)
    ciks: array[int] = array("q")
    offsets: array[int] = array("q")
    compressed: array[int] = array("q")
    sizes: array[int] = array("q")
    crcs: array[int] = array("L")
    methods: array[int] = array("H")
    seen = 0
    for header, name, extra in _directory_entries(file, offset, size):
        seen += 1
        found = _ENTRY.fullmatch(name)
        if found is None:
            continue
        flags, method, crc, packed, unpacked, local = (
            header[3],
            header[4],
            header[7],
            header[8],
            header[9],
            header[16],
        )
        if flags & 0x1:
            raise BulkUnreadable(f"{name.decode('ascii')} is encrypted")
        unpacked, packed, local = _zip64_sizes(extra, unpacked, packed, local)
        ciks.append(int(found.group(1)))
        offsets.append(local)
        compressed.append(packed)
        sizes.append(unpacked)
        crcs.append(crc)
        methods.append(method)
    if seen != count:
        raise BulkUnreadable(f"the directory lists {seen} entries, not the {count} it declares")
    index = _Index(ciks, offsets, compressed, sizes, crcs, methods)
    if any(before > after for before, after in zip(ciks, ciks[1:])):
        # The SEC writes both files in CIK order; another order is sorted, at a passing cost.
        order = sorted(range(len(ciks)), key=ciks.__getitem__)
        index = _Index(
            ciks=array("q", (ciks[i] for i in order)),
            offsets=array("q", (offsets[i] for i in order)),
            compressed=array("q", (compressed[i] for i in order)),
            sizes=array("q", (sizes[i] for i in order)),
            crcs=array("L", (crcs[i] for i in order)),
            methods=array("H", (methods[i] for i in order)),
        )
    for before, after in zip(index.ciks, index.ciks[1:]):
        if before == after:
            raise BulkUnreadable(f"two entries for CIK {before:010d}")
    return index


def _directory(file: BinaryIO) -> tuple[int, int, int]:
    """The number of entries, the size and the offset of the zip's central directory."""
    end = file.seek(0, 2)
    tail_start = max(0, end - (_EOCD.size + _FULL16))
    file.seek(tail_start)
    tail = file.read()
    at = tail.rfind(struct.pack("<I", _END_OF_DIRECTORY))
    if at < 0 or len(tail) - at < _EOCD.size:
        raise BulkUnreadable("no end of central directory: not a zip")
    count, size, offset = (int(v) for v in _EOCD.unpack_from(tail, at)[4:7])
    if count == _FULL16 or size == _FULL32 or offset == _FULL32:
        locator_at = tail_start + at - _LOCATOR.size
        if locator_at < 0:
            raise BulkUnreadable("a zip64 end of directory with no locator")
        file.seek(locator_at)
        locator = _LOCATOR.unpack(_read_exactly(file, _LOCATOR.size))
        if locator[0] != _ZIP64_LOCATOR:
            raise BulkUnreadable("a zip64 end of directory with no locator")
        file.seek(int(locator[2]))
        record = _EOCD64.unpack(_read_exactly(file, _EOCD64.size))
        if record[0] != _ZIP64_END:
            raise BulkUnreadable("the zip64 locator points at no zip64 end of directory")
        count, size, offset = (int(v) for v in record[7:10])
    return count, size, offset


def _directory_entries(
    file: BinaryIO, offset: int, size: int
) -> Iterator[tuple[tuple[int, ...], bytes, bytes]]:
    """Each central-directory entry's fixed fields, name and extra field."""
    directory = _Chunks(file, offset, size)
    while directory.more():
        header = tuple(int(v) for v in _ENTRY_HEADER.unpack(directory.take(_ENTRY_HEADER.size)))
        if header[0] != _DIRECTORY_ENTRY:
            raise BulkUnreadable("the central directory holds something not an entry")
        name = directory.take(header[10])
        extra = directory.take(header[11])
        directory.take(header[12])
        yield header, name, extra


class _Chunks:
    """A span of a file read a chunk at a time: the central directory, never held whole."""

    def __init__(self, file: BinaryIO, offset: int, size: int) -> None:
        file.seek(offset)
        self._file = file
        self._left = size
        self._buffer = bytearray()
        self._at = 0

    def more(self) -> bool:
        return self._left > 0 or self._at < len(self._buffer)

    def take(self, length: int) -> bytes:
        while len(self._buffer) - self._at < length and self._left > 0:
            del self._buffer[: self._at]
            self._at = 0
            chunk = self._file.read(min(_CHUNK, self._left))
            if not chunk:
                raise BulkUnreadable("the central directory is cut short")
            self._left -= len(chunk)
            self._buffer += chunk
        if len(self._buffer) - self._at < length:
            raise BulkUnreadable("the central directory ends inside an entry")
        taken = bytes(self._buffer[self._at : self._at + length])
        self._at += length
        return taken


def _zip64_sizes(extra: bytes, unpacked: int, packed: int, local: int) -> tuple[int, int, int]:
    """The sizes and the local header's offset, from the zip64 extra field where the entry's own
    fields are full (0xFFFFFFFF); in that order, each present only if its own field is full."""
    if _FULL32 not in (unpacked, packed, local):
        return unpacked, packed, local
    at = 0
    while at + 4 <= len(extra):
        kind, length = struct.unpack_from("<HH", extra, at)
        if kind == _ZIP64_EXTRA:
            values = list(struct.unpack_from(f"<{length // 8}Q", extra, at + 4))
            fields = [unpacked, packed, local]
            for i, value in enumerate(fields):
                if value == _FULL32:
                    if not values:
                        raise BulkUnreadable("a zip64 extra field shorter than it must be")
                    fields[i] = int(values.pop(0))
            return fields[0], fields[1], fields[2]
        at += 4 + length
    raise BulkUnreadable("an entry's sizes are full but it has no zip64 extra field")


def _read_exactly(file: BinaryIO, length: int) -> bytes:
    data = file.read(length)
    if len(data) != length:
        raise BulkUnreadable("the zip ends early")
    return data
