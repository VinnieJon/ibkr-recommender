"""Acceptance times for filings loaded from history, one header per filing (Iter 4 t08).

The quarterly sets give a filing's date but not the moment it became public, and the entry rule
needs the moment (PRD AC-03). Each filing's header is about 2 KB, asked at the SEC's pace through the
fetcher. Only filings from the first scored year on are asked: earlier ones serve the labels, which
need months, not moments. The step is resumable by construction — a filled time drops the filing out
of the next ask — and bounded by ``limit``, so a first backfill can spread over several collections.
"""

from __future__ import annotations

from datetime import date

import structlog
from pydantic import BaseModel, ConfigDict, Field

from trading_agent.fetch import Fetcher, RateRefused, Refused
from trading_agent.sec.edgar import HeaderUnreadable, accepted_at, header_url
from trading_agent.state.disclosure_store import DisclosureStore

log = structlog.get_logger(__name__)

# PRD N2: purchases are scored from 2016-01-01, and a purchase is filed after it is made.
SCORED_FROM = date(2016, 1, 1)
# A header that is not there answers 404, and is skipped: it must not stop the filings after it, run
# after run. Any other refusal in a run this long means the SEC is refusing, not that headers are
# missing, and fails the step.
_REFUSALS_IN_A_ROW = 5
_NOT_THERE = 404


class Filled(BaseModel):
    """What one acceptance step did."""

    model_config = ConfigDict(frozen=True)

    filled: int = Field(ge=0)
    # Asked, but the header was refused or unreadable: the filing is asked again next time.
    missing: int = Field(ge=0)


def fill(
    fetcher: Fetcher, store: DisclosureStore, *, limit: int, filed_from: date = SCORED_FROM
) -> Filled:
    """Fetch the acceptance time of up to ``limit`` filings that lack one, oldest first.

    A refusal for rate, a source that cannot be reached, or a run of refusals propagates for the
    caller to record as a failed check, after the counts so far are logged.
    """
    filled = missing = refused_in_a_row = 0
    try:
        for filing in store.unaccepted_filings(filed_from, limit):
            try:
                header = fetcher.get(header_url(filing.issuer_cik, filing.accession)).body
                moment = accepted_at(header)
            except RateRefused:
                raise
            except (Refused, HeaderUnreadable) as exc:
                missing += 1
                log.warning("insider_acceptance_missing", accession=filing.accession, why=str(exc))
                blocked = isinstance(exc, Refused) and exc.status != _NOT_THERE
                refused_in_a_row = refused_in_a_row + 1 if blocked else 0
                if refused_in_a_row >= _REFUSALS_IN_A_ROW:
                    raise
                continue
            refused_in_a_row = 0
            filled += store.fill_acceptance_time(filing.accession, moment)
    except Exception:
        log.info("insider_acceptance_filled", finished=False, filled=filled, missing=missing)
        raise
    log.info("insider_acceptance_filled", finished=True, filled=filled, missing=missing)
    return Filled(filled=filled, missing=missing)
