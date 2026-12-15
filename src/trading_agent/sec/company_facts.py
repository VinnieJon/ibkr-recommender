"""One company's XBRL facts from the SEC's per-company API (candidates-additions t08; sad.md §3,
§6).

What the daily watch reads for a candidate that filed a new 10-Q or 10-K: the monthly bulk
``companyfacts.zip`` the selection streamed is out of date by then. The answer is the same JSON as one
entry of the bulk file, so the bulk reader's parser reads it, keeping only the concepts asked for —
the figures' own (``candidates.figures.CONCEPTS``). One request a company that reported, under the
SEC's pacing and the declared contact the fetcher keeps (Candidates N3).
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Final

from trading_agent.fetch import Fetcher
from trading_agent.sec.bulk_facts import CompanyFacts, read_facts

COMPANY_FACTS_API: Final = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"


def company_facts(fetcher: Fetcher, cik: str, concepts: Collection[str]) -> CompanyFacts:
    """``cik``'s facts for ``concepts``, ten digits as the candidates keep them. Raises the
    fetcher's errors — the SEC answers a company with no facts with 404 — or ``BulkUnreadable`` for
    an answer that is not that company's facts."""
    return read_facts(fetcher.get(COMPANY_FACTS_API.format(cik=cik)).body, cik, concepts)
