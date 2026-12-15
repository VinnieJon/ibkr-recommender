"""New Form 4s from the SEC's daily index (Iter 4 t09; sad.md §6 *A daily collection*; PRD N1).

Every day the SEC lists the day's filings in a master index. The step reads each day after the last
one it finished, fetches every Form 4 and 4/A listed — the whole submission, one request, which
carries the acceptance time — and stores the day in one transaction. Its cursor, the last day read,
moves only once a whole day is stored; a failure leaves it where it was, and the next collection
asks for that day again.

Which days exist comes from the quarter's folder listing, not from asking for each date: the SEC
answers a day with no index — a weekend, a holiday, today before it is published — with a refusal
indistinguishable from any other.
"""

from __future__ import annotations

import json
import re
from datetime import date, timedelta

import structlog
from pydantic import BaseModel, ConfigDict, Field

from trading_agent.fetch import Fetcher, RateRefused, Refused
from trading_agent.sec import form4
from trading_agent.sec.edgar import ARCHIVES
from trading_agent.sec.filing import Reported, facts, mostly_unread, save
from trading_agent.state.disclosure_store import DisclosureStore

log = structlog.get_logger(__name__)

_INDEX = f"{ARCHIVES}/edgar/daily-index"
_MASTER = re.compile(r"^master\.(\d{8})\.idx$")
_FORMS = frozenset({"4", "4/A"})
_PATH = re.compile(r"^edgar/data/\d+/(\d{10}-\d{2}-\d{6})\.txt$")
# A new quarter has no folder until its first index is published, after its first business day:
# within this many days of the quarter's start, a refused listing means "no days yet". Later, it
# means the SEC is refusing, and the step fails rather than report an empty quarter.
_NEW_QUARTER_DAYS = 7
# A listed filing the SEC will not serve is left out, so it cannot hold the cursor for good. A run
# of refusals this long means the SEC is refusing, not that filings are missing: the day fails, is
# stored not at all, and is read again next time.
_REFUSALS_IN_A_ROW = 5


class ListingUnreadable(Exception):
    """A quarter's folder listing or a day's index could not be read."""


class DayUnreadable(Exception):
    """Most of a day's Form 4s could not be read — unreadable, refused, naming no submission, or
    refused by a fact model (``filing.mostly_unread``): the SEC changed its format or served errors,
    far likelier than that many bad filings on one day."""


class Listed(BaseModel):
    """A Form 4 or 4/A as the day's index lists it."""

    model_config = ConfigDict(frozen=True)

    accession: str
    path: str = Field(description="Relative to the archives: edgar/data/<cik>/<accession>.txt")

    @property
    def url(self) -> str:
        return f"{ARCHIVES}/{self.path}"


class DayIndex(BaseModel):
    """A day's Form 4s and 4/As, and the rows naming one that could not be fetched."""

    model_config = ConfigDict(frozen=True)

    listed: tuple[Listed, ...]
    # The file name of each Form 4 row that does not name a submission.
    unusable: tuple[str, ...] = ()


class Collected(BaseModel):
    """What one daily step brought: the counts its check and the log are made of."""

    model_config = ConfigDict(frozen=True)

    days: tuple[date, ...] = Field(description="Read and stored this time, in order")
    filings_read: int = Field(ge=0, description="Form 4s and 4/As fetched")
    new_filings: int = Field(ge=0)
    new_purchases: int = Field(ge=0)
    new_trade_months: int = Field(ge=0)
    unreadable: int = Field(
        ge=0, description="Fetched, but not a readable Form 4, or refused by a fact model; left out"
    )
    malformed: int = Field(ge=0, description="Lines coded P that could be no purchase")
    missing: int = Field(ge=0, description="Listed, but refused or not addressable; left out")
    # The last day stored: the next step reads the days after it. Unchanged when no new day was
    # listed yet.
    covered_through: date


def quarter_of(day: date) -> tuple[int, int]:
    return day.year, (day.month - 1) // 3 + 1


def listing_url(year: int, quarter: int) -> str:
    return f"{_INDEX}/{year}/QTR{quarter}/index.json"


def master_url(day: date) -> str:
    year, quarter = quarter_of(day)
    return f"{_INDEX}/{year}/QTR{quarter}/master.{day:%Y%m%d}.idx"


def days_listed(body: bytes) -> list[date]:
    """The days a quarter's folder has a master index for."""
    try:
        items = json.loads(body)["directory"]["item"]
        names = [str(item["name"]) for item in items]
        stamps = [found.group(1) for name in names if (found := _MASTER.match(name))]
        return sorted(date(int(s[:4]), int(s[4:6]), int(s[6:])) for s in stamps)
    except (ValueError, KeyError, TypeError) as exc:
        raise ListingUnreadable(f"the folder listing: {type(exc).__name__}: {exc}") from exc


def read_master(body: bytes) -> DayIndex:
    """The day's Form 4s and 4/As, once each: the index lists a filing under every party's CIK.

    A row is read from both ends — CIK first, form type, date and file name last — because a
    company's name may itself hold the separator.
    """
    lines = body.decode("latin-1").splitlines()
    try:
        start = next(n for n, line in enumerate(lines) if line.startswith("-----")) + 1
    except StopIteration as exc:
        raise ListingUnreadable("the day's index has no table") from exc
    listed: dict[str, Listed] = {}
    unusable: list[str] = []
    for line in lines[start:]:
        parts = line.split("|")
        if len(parts) < 5 or parts[-3] not in _FORMS:
            continue
        path = parts[-1]
        found = _PATH.match(path)
        if found is None:
            unusable.append(path)
            continue
        listed.setdefault(found.group(1), Listed(accession=found.group(1), path=path))
    return DayIndex(listed=tuple(listed[a] for a in sorted(listed)), unusable=tuple(unusable))


def collect(
    fetcher: Fetcher,
    store: DisclosureStore,
    *,
    after: date,
    today: date,
    held: frozenset[str] | None = None,
) -> Collected:
    """Every day after ``after`` up to ``today`` (a New York date) that has an index, oldest first.

    ``held`` is the set of symbols the broker reports as held in the account, for the mark on
    each new purchase (PRD AC-08); None when the broker could not be read. A failure to fetch an
    index, a refusal for rate, or a run of refused filings propagates as the fetch error, and a day
    most of whose Form 4s could not be read as :class:`DayUnreadable`, for the caller to record as a
    failed check — after the days already stored are logged, since no check will count them.
    """
    counts = _Counts(covered_through=after)
    try:
        for day in _days(fetcher, after, today):
            _collect_day(fetcher, store, day, held, counts)
    except Exception:
        log.info("insider_filings_collected", finished=False, **counts.logged())
        raise
    log.info("insider_filings_collected", finished=True, **counts.logged())
    return counts.collected()


class _Day(BaseModel):
    """One day's tallies: added to the step's once the day is stored, and logged as they are. The
    names are the step's own, in :class:`Collected`."""

    model_config = ConfigDict(frozen=True)

    filings_read: int
    new_filings: int
    new_purchases: int
    new_trade_months: int
    unreadable: int
    malformed: int
    missing: int


class _Counts:
    """The step's tallies, kept outside the loop so a failure half-way can still report them."""

    def __init__(self, *, covered_through: date) -> None:
        self.days: list[date] = []
        self.filings_read = self.new_filings = self.new_purchases = 0
        self.new_trade_months = self.unreadable = self.missing = self.malformed = 0
        self.covered_through = covered_through

    def collected(self) -> Collected:
        return Collected(
            days=tuple(self.days),
            filings_read=self.filings_read,
            new_filings=self.new_filings,
            new_purchases=self.new_purchases,
            new_trade_months=self.new_trade_months,
            unreadable=self.unreadable,
            malformed=self.malformed,
            missing=self.missing,
            covered_through=self.covered_through,
        )

    def logged(self) -> dict[str, object]:
        return self.collected().model_dump(mode="json")

    def add(self, day: date, one: _Day) -> None:
        """A day stored: its tallies join the step's, and one line in the log shows how far a
        backfill of many days is — and, in daily running, the day's counts."""
        tallies = one.model_dump()
        for name, value in tallies.items():
            setattr(self, name, getattr(self, name) + value)
        self.days.append(day)
        self.covered_through = day
        log.info("insider_day_collected", day=day.isoformat(), **tallies)


def _days(fetcher: Fetcher, after: date, today: date) -> list[date]:
    days: list[date] = []
    year, quarter = quarter_of(after + timedelta(days=1))
    last = quarter_of(today)
    while (year, quarter) <= last:
        try:
            body = fetcher.get(listing_url(year, quarter)).body
        except RateRefused:
            raise
        except Refused:
            begun = date(year, 3 * quarter - 2, 1)
            if (year, quarter) != last or (today - begun).days >= _NEW_QUARTER_DAYS:
                raise
            break
        days.extend(d for d in days_listed(body) if after < d <= today)
        year, quarter = (year + 1, 1) if quarter == 4 else (year, quarter + 1)
    return sorted(days)


def _collect_day(
    fetcher: Fetcher,
    store: DisclosureStore,
    day: date,
    held: frozenset[str] | None,
    counts: _Counts,
) -> None:
    index = read_master(fetcher.get(master_url(day)).body)
    for path in index.unusable:
        log.warning(
            "insider_filing_unreadable", accession=None, why=f"the day's index lists {path!r}"
        )
    # Counted into the step only once the day is stored, so a failed day counts for nothing.
    missing, unreadable, fetched = len(index.unusable), 0, 0
    listed = len(index.listed) + len(index.unusable)
    reported: list[Reported] = []
    refused_in_a_row = 0
    for filing in index.listed:
        # Once most of the day is lost the day fails whatever the rest says: asking for the rest
        # would only cost the SEC's requests and a warning line each, every collection it fails.
        _fail_if_mostly_unread(day, listed, missing + unreadable)
        try:
            body = fetcher.get(filing.url).body
        except RateRefused:
            raise
        except Refused as exc:
            refused_in_a_row += 1
            if refused_in_a_row >= _REFUSALS_IN_A_ROW:
                raise
            missing += 1
            log.warning("insider_filing_unreadable", accession=filing.accession, why=exc.reason)
            continue
        refused_in_a_row = 0
        fetched += 1
        try:
            read = form4.read(body)
            if read.accession != filing.accession:
                raise form4.Form4Unreadable(f"the submission is {read.accession}")
        except form4.Form4Unreadable as exc:
            # The same text every time: asking again would not help, and the day must not wait.
            unreadable += 1
            log.warning("insider_filing_unreadable", accession=filing.accession, why=str(exc))
            continue
        reported.append(read)
    got = facts(reported, held=held)
    unreadable += got.refused
    _fail_if_mostly_unread(day, listed, missing + unreadable)
    with store.transaction():
        stored = save(store, got)
    counts.add(
        day,
        _Day(
            filings_read=fetched,
            new_filings=stored.new_filings,
            new_purchases=stored.new_purchases,
            new_trade_months=stored.new_trade_months,
            unreadable=unreadable,
            malformed=got.malformed,
            missing=missing,
        ),
    )


def _fail_if_mostly_unread(day: date, listed: int, unread: int) -> None:
    if mostly_unread(listed, unread):
        raise DayUnreadable(
            f"{unread} of the {listed} Form 4s listed for {day.isoformat()} could not be read: "
            "the SEC changed its format, or served errors"
        )
