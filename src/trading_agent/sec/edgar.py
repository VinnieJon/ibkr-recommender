"""Where EDGAR keeps a filing, and the one moment its header gives: when the SEC accepted it."""

from __future__ import annotations

import re
from datetime import datetime, timezone

from trading_agent.scoring.method import NEW_YORK

SITE = "https://www.sec.gov"
ARCHIVES = f"{SITE}/Archives"

# The SEC's header writes the acceptance time in Eastern time, without a zone: 20260930163111 is
# 16:31:11 New York time, 20:31:11 UTC (checked against the SEC's own JSON, which gives UTC).
_ACCEPTED = re.compile(rb"<ACCEPTANCE-DATETIME>\s*(\d{14})")


class HeaderUnreadable(Exception):
    """A filing's header without a readable acceptance time."""


def folder(issuer_cik: str, accession: str) -> str:
    """The filing's folder: EDGAR files it under every party's CIK, the issuer's among them."""
    return f"{ARCHIVES}/edgar/data/{int(issuer_cik)}/{accession.replace('-', '')}"


def header_url(issuer_cik: str, accession: str) -> str:
    """The filing's header alone — about 2 KB, against tens for the whole submission."""
    return f"{folder(issuer_cik, accession)}/{accession}.hdr.sgml"


def accepted_at(header: bytes) -> datetime:
    """When the SEC accepted the filing, in UTC, from its header (or from the whole submission,
    which begins with the same header)."""
    found = _ACCEPTED.search(header)
    if found is None:
        raise HeaderUnreadable("no ACCEPTANCE-DATETIME in the header")
    try:
        local = datetime.strptime(found.group(1).decode("ascii"), "%Y%m%d%H%M%S")
    except ValueError as exc:
        raise HeaderUnreadable(f"ACCEPTANCE-DATETIME {found.group(1)!r}: {exc}") from exc
    return local.replace(tzinfo=NEW_YORK).astimezone(timezone.utc)
