"""Insider history from the SEC's quarterly Insider Transactions Data Sets (Iter 4 t08; research.md
§3).

One zip per quarter of filing dates, eight tab-separated tables. Only four are read: the
submissions, their reporting owners, the non-derivative transactions and the footnotes. Each quarter
is stored in one transaction together with its record in ``bulk_quarters``, so a load stopped half
way keeps the quarters it finished and the next one starts at the quarter after them.

The sets have no acceptance times; :mod:`trading_agent.sec.acceptance` fills them in per filing.
"""

from __future__ import annotations

import csv
import io
import re
import zipfile
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date

import structlog
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from trading_agent.fetch import Fetcher
from trading_agent.scoring.method import LABEL_YEARS
from trading_agent.sec.edgar import SITE
from trading_agent.sec.filing import (
    Facts,
    Line,
    Owner,
    Reported,
    acquired,
    facts,
    mostly_unread,
    number,
    save,
    ordered_footnotes,
    owner_cik,
    why,
)
from trading_agent.state.disclosure_store import DisclosureStore

log = structlog.get_logger(__name__)

# The page that links every quarter's zip. The links are read from it rather than built: the SEC
# moved the newest quarters to another folder in 2026, and an address built from the pattern would
# have missed them.
DATA_SETS_PAGE = f"{SITE}/data-research/sec-markets-data/insider-transactions-data-sets"
_LINK = re.compile(r'href="(/files/[^"]*/(\d{4})q([1-4])_form345\.zip)"')

# Purchases are scored from 2016 (PRD N2); an insider's label for 2016 comes from the three
# calendar years before it, so the history starts that many years earlier.
FIRST_YEAR = 2016 - LABEL_YEARS

# The months as the sets write them: 31-JUL-2026. Named here rather than parsed with %b, which
# follows the process's locale.
_MONTHS = {
    m: n
    for n, m in enumerate(
        ("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"), 1
    )
}
# The footnote columns on a line's own fields — the title, the date, the coding, the amounts — and
# not those on the holding after it or on the nature of the ownership (sec.filing.Line).
_OWN_FOOTNOTES = (
    "SECURITY_TITLE_FN",
    "TRANS_DATE_FN",
    "DEEMED_EXECUTION_DATE_FN",
    "EQUITY_SWAP_TRANS_CD_FN",
    "TRANS_TIMELINESS_FN",
    "TRANS_SHARES_FN",
    "TRANS_PRICEPERSHARE_FN",
    "TRANS_ACQUIRED_DISP_CD_FN",
)
_TABLES = ("SUBMISSION.tsv", "REPORTINGOWNER.tsv", "NONDERIV_TRANS.tsv", "FOOTNOTES.tsv")
# The largest member any quarter has had is under 40 MB; far more is not a data set.
_MAX_MEMBER_BYTES = 500_000_000


class DataSetUnreadable(Exception):
    """The page or a quarter's zip could not be read as the SEC publishes them."""


class Quarter(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str = Field(pattern=r"^\d{4}Q[1-4]$")
    url: str

    @property
    def end(self) -> date:
        """The last filing date the quarter covers: where the daily index takes over."""
        month, day = _QUARTER_ENDS[int(self.name[5])]
        return date(int(self.name[:4]), month, day)


_QUARTER_ENDS = {1: (3, 31), 2: (6, 30), 3: (9, 30), 4: (12, 31)}


class Loaded(BaseModel):
    """What one history step stored: the counts its check and the log are made of."""

    model_config = ConfigDict(frozen=True)

    quarters: tuple[str, ...] = Field(description="Loaded this time, in order")
    new_filings: int = Field(ge=0)
    new_purchases: int = Field(ge=0)
    new_trade_months: int = Field(ge=0)
    # The newest quarter the SEC publishes, loaded now or before: where the daily index takes over.
    latest: str | None


def quarters(page: bytes) -> list[Quarter]:
    """Every quarter the data sets page links, from the first year the history needs, in order."""
    found = {
        f"{year}Q{q}": Quarter(name=f"{year}Q{q}", url=SITE + path)
        for path, year, q in _LINK.findall(page.decode("utf-8", errors="replace"))
        if int(year) >= FIRST_YEAR
    }
    if not found:
        raise DataSetUnreadable("the data sets page links no quarter's zip")
    return [found[name] for name in sorted(found)]


def load(fetcher: Fetcher, store: DisclosureStore) -> Loaded:
    """Every quarter not loaded yet, oldest first, each stored whole or not at all.

    A failure to fetch or read a quarter propagates, for the caller to record as a failed check —
    after the counts of the quarters already stored are logged, since no check will count them.
    """
    listed = quarters(fetcher.get(DATA_SETS_PAGE).body)
    done = store.loaded_quarters()
    loaded: list[str] = []
    totals = {"new_filings": 0, "new_purchases": 0, "new_trade_months": 0}
    try:
        for quarter in listed:
            if quarter.name in done:
                continue
            got = read_quarter(fetcher.get(quarter.url).body)
            with store.transaction():
                stored = save(store, got)
                store.record_bulk_quarter(quarter.name, got.trade_lines)
            for key, value in stored.model_dump().items():
                totals[key] += value
            loaded.append(quarter.name)
            log.info(
                "insider_quarter_loaded",
                quarter=quarter.name,
                trade_lines=got.trade_lines,
                no_insider=got.no_insider,
                malformed=got.malformed,
                **stored.model_dump(),
            )
    except Exception:
        log.info("insider_history_loaded", finished=False, quarters=loaded, **totals)
        raise
    log.info("insider_history_loaded", finished=True, quarters=loaded, **totals)
    return Loaded(quarters=tuple(loaded), latest=listed[-1].name, **totals)


def read_quarter(body: bytes) -> Facts:
    """The facts one quarter's zip holds. A malformed filing costs only itself; a zip that is not
    a data set fails the quarter, and so does one most of whose filings cannot be read — a change of
    format, which would otherwise leave the quarter loaded, and empty, for good
    (``filing.mostly_unread``)."""
    try:
        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            for name in _TABLES:
                if archive.getinfo(name).file_size > _MAX_MEMBER_BYTES:
                    raise DataSetUnreadable(f"{name} unpacks to {archive.getinfo(name).file_size}")
            refused: list[str] = []
            reported = list(_reported(archive, refused))
    except (zipfile.BadZipFile, KeyError, UnicodeDecodeError, csv.Error) as exc:
        raise DataSetUnreadable(f"{type(exc).__name__}: {exc}") from exc
    got = facts(reported)
    listed, unread = len(reported) + len(refused), len(refused) + got.refused
    if mostly_unread(listed, unread):
        raise DataSetUnreadable(
            f"{unread} of the {listed} filings with an open-market line could not be read: "
            "the SEC changed its format"
        )
    return got


def _rows(archive: zipfile.ZipFile, name: str) -> Iterator[dict[str, str]]:
    with archive.open(name) as raw:
        text = io.TextIOWrapper(raw, encoding="utf-8", newline="")
        reader = csv.DictReader(text, delimiter="\t")
        for row in reader:
            # A row cut short reads as None in its missing columns.
            yield {k: (v or "").strip() for k, v in row.items() if k is not None}


@dataclass(frozen=True)
class _Trade:
    """The part of an open-market row a filing needs; a quarter holds tens of thousands."""

    sk: int
    code: str
    day: str
    shares: str
    price: str
    acquired: str
    # Only a purchase's footnotes are ever read; a sale's are not kept.
    footnote_ids: tuple[str, ...]


def _reported(archive: zipfile.ZipFile, refused: list[str]) -> Iterator[Reported]:
    """The quarter's filings that have an open-market line, with their owners and lines; the
    accession of each one that could not be read is added to ``refused``.

    Streams each table once and keeps only what those filings need, so a quarter's tens of
    megabytes of footnotes are never held whole. A row that cannot belong to its filing — a key or
    a CIK that is not a number — makes that one filing unreadable, not the quarter.
    """
    # Every line of a filing is ranked, whatever its code, so its numbers match the Form 4's order.
    ranks: dict[str, list[int]] = defaultdict(list)
    trades: dict[str, list[_Trade]] = defaultdict(list)
    broken: dict[str, str] = {}
    for row in _rows(archive, "NONDERIV_TRANS.tsv"):
        accession = row["ACCESSION_NUMBER"]
        try:
            sk = int(row["NONDERIV_TRANS_SK"])
        except ValueError:
            broken.setdefault(accession, f"NONDERIV_TRANS_SK {row['NONDERIV_TRANS_SK']!r}")
            continue
        ranks[accession].append(sk)
        if row["TRANS_CODE"] in {"P", "S"}:
            trades[accession].append(
                _Trade(
                    sk=sk,
                    code=row["TRANS_CODE"],
                    day=row["TRANS_DATE"],
                    shares=row["TRANS_SHARES"],
                    price=row["TRANS_PRICEPERSHARE"],
                    acquired=row["TRANS_ACQUIRED_DISP_CD"],
                    footnote_ids=_footnote_ids(row) if row["TRANS_CODE"] == "P" else (),
                )
            )
    owners: dict[str, list[Owner]] = defaultdict(list)
    for row in _rows(archive, "REPORTINGOWNER.tsv"):
        accession = row["ACCESSION_NUMBER"]
        if accession in trades:
            try:
                owners[accession].append(_owner(row))
            except (ValidationError, ValueError) as exc:
                broken.setdefault(accession, f"an owner: {why(exc)}")
    wanted = {
        (accession, fn)
        for accession, lines in trades.items()
        for t in lines
        for fn in t.footnote_ids
    }
    notes: dict[str, dict[str, str]] = defaultdict(dict)
    for row in _rows(archive, "FOOTNOTES.tsv"):
        if (row["ACCESSION_NUMBER"], row["FOOTNOTE_ID"]) in wanted:
            notes[row["ACCESSION_NUMBER"]][row["FOOTNOTE_ID"]] = row["FOOTNOTE_TXT"]
    for row in _rows(archive, "SUBMISSION.tsv"):
        accession = row["ACCESSION_NUMBER"]
        # A broken row may have been the filing's only trade, so its filing is reported either way.
        if accession not in trades and accession not in broken:
            continue
        order = {sk: n for n, sk in enumerate(sorted(ranks[accession]), 1)}
        try:
            if accession in broken:
                raise ValueError(broken[accession])
            filed = _date(row["FILING_DATE"])
            if filed is None:
                raise ValueError(f"FILING_DATE {row['FILING_DATE']!r} is not a date")
            yield Reported(
                accession=accession,
                document_type=row["DOCUMENT_TYPE"],
                filed_date=filed,
                accepted_at=None,
                issuer_cik=owner_cik(row["ISSUERCIK"]),
                issuer_name=row["ISSUERNAME"],
                ticker=row["ISSUERTRADINGSYMBOL"] or None,
                owners=tuple(owners[accession]),
                lines=tuple(_line(t, order[t.sk], notes[accession]) for t in trades[accession]),
            )
        except (ValidationError, ValueError) as exc:
            # One malformed filing costs only itself.
            refused.append(accession)
            log.warning(
                "insider_filing_unreadable",
                accession=accession,
                why=why(exc),
            )


def _owner(row: dict[str, str]) -> Owner:
    # 'Director,Officer', 'TenPercentOwner' — and in older sets, 'TenPercentOwnerOther', unseparated.
    relationship = row["RPTOWNER_RELATIONSHIP"]
    return Owner(
        cik=owner_cik(row["RPTOWNERCIK"]),
        name=row["RPTOWNERNAME"],
        director="Director" in relationship,
        officer="Officer" in relationship,
    )


def _footnote_ids(row: dict[str, str]) -> tuple[str, ...]:
    # 'F1' or 'F1, F2', on any of the line's own fields.
    return tuple(
        fn.strip()
        for column in _OWN_FOOTNOTES
        for fn in row.get(column, "").split(",")
        if fn.strip()
    )


def _line(trade: _Trade, line_no: int, notes: dict[str, str]) -> Line:
    return Line(
        line_no=line_no,
        code=trade.code,
        transaction_date=_date(trade.day),
        shares=number(trade.shares),
        price=number(trade.price),
        acquired=acquired(trade.acquired),
        footnotes=ordered_footnotes(trade.footnote_ids, notes),
    )


def _date(text: str) -> date | None:
    """'31-JUL-2026' as a date; None for a blank or unreadable one."""
    parts = text.split("-")
    if len(parts) != 3 or parts[1].upper() not in _MONTHS:
        return None
    try:
        return date(int(parts[2]), _MONTHS[parts[1].upper()], int(parts[0]))
    except ValueError:
        return None
