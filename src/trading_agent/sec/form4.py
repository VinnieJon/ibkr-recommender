"""One Form 4 or 4/A as the SEC disseminates it: the whole submission, header and XML (Iter 4 t09).

The submission's text file is one request: its header gives the acceptance time and the filing date,
and the ownership document inside it gives the issuer, the owners and the lines. It is read into
the same :class:`~trading_agent.sec.filing.Reported` as a quarterly data set row, so the rules of
:func:`~trading_agent.sec.filing.facts` apply to both.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from datetime import date

from pydantic import ValidationError

from trading_agent.sec.edgar import HeaderUnreadable, accepted_at
from trading_agent.sec.filing import (
    Line,
    Owner,
    Reported,
    acquired,
    number,
    ordered_footnotes,
    owner_cik,
    why,
)

_XML = re.compile(rb"<XML>\s*(.*?)\s*</XML>", re.DOTALL)
_FILED = re.compile(rb"FILED AS OF DATE:\s*(\d{8})")
_ACCESSION = re.compile(rb"ACCESSION NUMBER:\s*(\d{10}-\d{2}-\d{6})")
# The parts of a transaction that describe the holding after it, not the purchase: their footnotes
# are not the line's own (sec.filing.Line).
_HOLDING = frozenset({"postTransactionAmounts", "ownershipNature"})


class Form4Unreadable(Exception):
    """A submission that is not a readable Form 4: no ownership document, or one without the fields
    a filing needs."""


def read(body: bytes) -> Reported:
    """The filing in one submission text file."""
    try:
        moment = accepted_at(body)
    except HeaderUnreadable as exc:
        raise Form4Unreadable(str(exc)) from exc
    filed = _FILED.search(body)
    accession = _ACCESSION.search(body)
    if filed is None or accession is None:
        raise Form4Unreadable("the header lacks the accession number or the filing date")
    document = _document(body)
    notes = _footnotes(document)
    try:
        issuer = _child(document, "issuer")
        return Reported(
            accession=accession.group(1).decode("ascii"),
            document_type=_text(document, "documentType"),
            filed_date=_day(filed.group(1).decode("ascii")),
            accepted_at=moment,
            issuer_cik=owner_cik(_text(issuer, "issuerCik")),
            issuer_name=_text(issuer, "issuerName"),
            ticker=_text(issuer, "issuerTradingSymbol") or None,
            owners=tuple(_owner(o) for o in document.iter("reportingOwner")),
            lines=tuple(
                _line(n, t, notes)
                for n, t in enumerate(document.iter("nonDerivativeTransaction"), 1)
            ),
        )
    except (ValidationError, ValueError) as exc:
        raise Form4Unreadable(why(exc)) from exc


def _document(body: bytes) -> ET.Element:
    for found in _XML.finditer(body):
        xml = found.group(1)
        if b"<ownershipDocument" not in xml:
            continue
        # A Form 4 never declares a document type; one that does is refused before parsing, so no
        # entity in it is ever expanded.
        if b"<!DOCTYPE" in xml or b"<!ENTITY" in xml:
            raise Form4Unreadable("the ownership document declares a DOCTYPE")
        try:
            root = ET.fromstring(xml)
        except (ET.ParseError, LookupError, ValueError) as exc:
            # LookupError, ValueError: an encoding the declaration names that Python does not know.
            raise Form4Unreadable(f"the ownership document is not XML: {exc}") from exc
        if root.tag != "ownershipDocument":
            raise Form4Unreadable(f"the XML is a {root.tag}, not an ownership document")
        return root
    raise Form4Unreadable("no ownership document in the submission")


def _child(parent: ET.Element, tag: str) -> ET.Element:
    found = parent.find(tag)
    if found is None:
        raise ValueError(f"no {tag}")
    return found


def _text(parent: ET.Element, path: str) -> str:
    """The text at ``path``, stripped; empty when the element is missing or blank."""
    found = parent.find(path)
    return "" if found is None or found.text is None else found.text.strip()


def _flag(parent: ET.Element, path: str) -> bool:
    return _text(parent, path).lower() in {"1", "true"}


def _owner(element: ET.Element) -> Owner:
    return Owner(
        cik=owner_cik(_text(element, "reportingOwnerId/rptOwnerCik")),
        name=_text(element, "reportingOwnerId/rptOwnerName"),
        director=_flag(element, "reportingOwnerRelationship/isDirector"),
        officer=_flag(element, "reportingOwnerRelationship/isOfficer"),
    )


def _footnotes(document: ET.Element) -> dict[str, str]:
    return {note.get("id", ""): "".join(note.itertext()) for note in document.iter("footnote")}


def _own_footnote_ids(element: ET.Element) -> Iterator[str]:
    """The footnotes on a transaction's own fields, wherever they sit: on the title, the date,
    the coding, the amounts — but not on the holding after it or the nature of the ownership."""
    for child in element:
        if child.tag in _HOLDING:
            continue
        if child.tag == "footnoteId":
            yield child.get("id", "")
        yield from _own_footnote_ids(child)


def _line(n: int, element: ET.Element, notes: dict[str, str]) -> Line:
    code = _text(element, "transactionAmounts/transactionAcquiredDisposedCode/value")
    when = _text(element, "transactionDate/value")
    return Line(
        line_no=n,
        code=_text(element, "transactionCoding/transactionCode"),
        # '2026-09-28', sometimes with a zone after it: '2026-09-28-05:00'.
        transaction_date=_date_or_none(when[:10]),
        shares=number(_text(element, "transactionAmounts/transactionShares/value")),
        price=number(_text(element, "transactionAmounts/transactionPricePerShare/value")),
        acquired=acquired(code),
        footnotes=ordered_footnotes(_own_footnote_ids(element), notes),
    )


def _day(text: str) -> date:
    """The header's filing date: '20260930'."""
    return date(int(text[:4]), int(text[4:6]), int(text[6:8]))


def _date_or_none(text: str) -> date | None:
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None
