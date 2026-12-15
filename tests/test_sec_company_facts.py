"""One company's facts from the SEC's per-company API (candidates-additions t08): the bulk entry's
shape, the concepts asked for only. Synthetic identifiers only."""

from __future__ import annotations

import json

import pytest

from trading_agent.fetch import Refused
from trading_agent.sec.bulk_facts import BulkUnreadable
from trading_agent.sec.company_facts import COMPANY_FACTS_API, company_facts

CIK = "0000000042"
REVENUE = "us-gaap:Revenues"


def _units(value: float) -> dict[str, object]:
    return {
        "units": {
            "USD": [
                {
                    "start": "2026-07-01",
                    "end": "2026-09-30",
                    "val": value,
                    "accn": "0000000042-26-000009",
                    "fy": 2026,
                    "fp": "Q3",
                    "form": "10-Q",
                    "filed": "2026-11-05",
                }
            ]
        }
    }


BODY = json.dumps(
    {
        "cik": 42,
        "entityName": "Test Co 42",
        "facts": {
            "us-gaap": {"Revenues": _units(812.4e6), "AdvertisingExpense": _units(1.0e6)},
            "dei": {"EntityCommonStockSharesOutstanding": _units(1.0e8)},
        },
    }
).encode()


class _Answered:
    def __init__(self, body: bytes) -> None:
        self.body = body


class _Fetcher:
    def __init__(self, answer: bytes | Exception) -> None:
        self.answer = answer
        self.urls: list[str] = []

    def get(self, url: str) -> _Answered:
        self.urls.append(url)
        if isinstance(self.answer, Exception):
            raise self.answer
        return _Answered(self.answer)


def test_one_company_is_asked_for_and_only_the_concepts_named_are_kept() -> None:
    fetcher = _Fetcher(BODY)
    facts = company_facts(fetcher, CIK, {REVENUE})  # type: ignore[arg-type]
    assert fetcher.urls == ["https://data.sec.gov/api/xbrl/companyfacts/CIK0000000042.json"]
    assert facts.cik == CIK and facts.name == "Test Co 42"
    assert set(facts.concepts) == {REVENUE}


def test_an_answer_for_another_company_is_refused() -> None:
    with pytest.raises(BulkUnreadable, match="the entry is for CIK"):
        company_facts(_Fetcher(BODY), "0000000043", {REVENUE})  # type: ignore[arg-type]


def test_an_answer_that_is_not_facts_is_refused() -> None:
    with pytest.raises(BulkUnreadable, match="the facts of CIK 0000000042"):
        company_facts(_Fetcher(b"<html>busy</html>"), CIK, {REVENUE})  # type: ignore[arg-type]


def test_the_fetchers_refusal_reaches_the_caller() -> None:
    # A company with no facts at all: the SEC answers 404, and the watch leaves its figures pending.
    url = COMPANY_FACTS_API.format(cik=CIK)
    with pytest.raises(Refused):
        company_facts(_Fetcher(Refused("sec", url, 404)), CIK, {REVENUE})  # type: ignore[arg-type]
