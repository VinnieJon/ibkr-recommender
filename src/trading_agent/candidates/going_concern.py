"""Doubt about continuing as a going concern, in a company's latest 10-K (Candidates t08; PRD
AC-05; candidates sad §8 *Warning signs*).

The one warning sign read from prose. :func:`read_document` reads a 10-K's primary document, as
bytes with its content type, to :class:`Found` with the sentence that states the doubt, or
:class:`NotFound`; :func:`check` fetches the document from the SEC first, and types what stops it
being read as :class:`Unreadable`.

**The text** is what a reader sees: scripts, styles, the head, comments and the hidden XBRL header
(``<ix:header>``) of an inline XBRL document are dropped with their content; every other tag is
dropped and its text kept — a block tag (``<p>``, ``<div>``, ``<td>``, ``<br>``) ends a line, an
inline one (``<span>``, ``<font>``, ``<ix:nonNumeric>``) leaves nothing, as a browser joins them;
then entities are unescaped and whitespace collapsed. A sentence ends at its full stop, or at the
end of a block when the next begins with a capital or a digit, so a heading is not read into the
sentence under it. No HTML library is used: these are regular expressions over a few megabytes,
and a 10-K needs no more.

**The rule.** A 10-K states the doubt when one of its sentences is a *statement* of it, and none
says the doubt was *alleviated*. Case is ignored throughout; the examples are from the recorded
10-Ks under ``tests/fixtures/candidates/tenk/``.

A *statement* is a sentence with "substantial doubt" that also names "going concern" — or says
"continue" and has "going concern" within 400 characters, as under a heading *Going Concern* — and
is none of these five:

1. **Negated.** Anywhere before "substantial doubt" in its sentence: *no* (not "No. 4"), *not*,
   *-n't*, *never*, *neither*, *nor*, *none*, *nothing*, *without*, *cannot*, *absence*. Or after
   it, in its clause — up to a comma, a semicolon or a colon: *not*, *-n't*, *never*, *no longer*.
   The accounting policy most large companies print, here Willis Towers Watson's:

       Management has concluded that there are no conditions or events, considered in the
       aggregate, that raise substantial doubt about our ability to continue as a going concern
       within one year after the date of these financial statements.

2. **Hypothetical.** Anywhere before it in its sentence, a modal — *could*, *may* (not the month,
   "May 31"), *might*, *would*, *will*, *can*, *shall*, *should*, *must* — or a condition — *if*,
   *unless*, *whether*, *when*, *whenever*, *absent*, *assuming*, *any*, *potential(ly)*,
   *possible*, *possibly*, *possibility*, *in the event*, *risk that*, *risk of*. Or after it, in
   its clause, a modal, *if*, *unless* or *whether*. The same policy's first sentence, and Riot
   Platforms' risk factor:

       Management evaluates at each annual and interim period whether there are conditions or
       events, considered in the aggregate, that raise substantial doubt about our ability to
       continue as a going concern within one year after the date that the consolidated financial
       statements are issued.

       Any sustained decline in the value of bitcoin, or any inability to repurpose or redeploy our
       miners, could materially and adversely affect our business, financial condition, and
       results of operations, and could raise substantial doubt about our ability to continue as a
       going concern.

3. **Past.** Before it: *previously*, *formerly*, *historically*, *in the past*, *prior to*,
   *prior year(s)*, *prior period(s)*, *prior fiscal year*, and *had* with *raised*, *been*,
   *existed*, *expressed*, *included*, *concluded*, *determined* or *disclosed*.
4. **Someone else's.** Anywhere in the sentence: a customer, client, tenant, lessee, operator,
   borrower, counterparty, investee, equity method, supplier, vendor, licensee, franchisee,
   distributor, partner, joint venture, issuer, obligor, guarantor, seller, acquiree, acquired
   company, business or entity, predecessor, portfolio company, subsidiary, affiliate or parent —
   a company reporting another's doubt, as a landlord reports a tenant's. Americas Car-Mart's
   forward-looking bullet is passed over for its "customers", at no cost: the 10-K states the doubt
   nine times elsewhere.
5. **About its going.** Anywhere in the sentence: *alleviate*, *remove*, *eliminate* or *resolve*,
   in any form, or *no longer*. "Management has concluded that its plans ... do not alleviate the
   substantial doubt" is about the plans; the sentence after it is the statement ("Therefore,
   there is substantial doubt...").

Words before the doubt count only outside an aside that a comma closes, ", which ... ,": an
auditor's paragraph in Car-Mart's 10-K reads "The Company's ability to achieve the foregoing
elements of its business, which may be necessary to permit the realization of assets ..., is
uncertain and raises substantial doubt about its ability to continue as a going concern", and its
*may* governs nothing about the doubt.

*Alleviated* is a sentence, about a going concern as above, in which the doubt itself goes: right
after *alleviate*, *remove*, *eliminate* or *resolve* in any form ("these plans alleviate the
substantial doubt", "the removal of substantial doubt"), or followed within 150 characters by "has
(been) alleviated" — removed, eliminated, resolved; has, have, had, was, were, is, are — or "no
longer exists" — existed, is present, applies, remains. Before it, or in that gap, none of these: a
negation as in 1; *if*, *unless*, *whether*, *in the event*, *assuming*, *absent*, *risk*; *could*,
*may*, *might*. Not *to* as a purpose ("plans to alleviate", "intended to alleviate" — but
"sufficient to alleviate" is a conclusion and counts), and no negation after it in its clause. So
"these actions eliminated our debt, and substantial doubt remains" alleviates nothing: one
alleviation clears the whole 10-K, so it has to be the doubt's own. Solo Brands' and Power
Solutions International's:

    Accordingly, management believes these plans alleviate the substantial doubt about the
    Company's ability to continue as a going concern for at least the twelve months following the
    issuance of these financial statements.

    Due to the successful refinancing of its debt, the Company concluded that substantial doubt
    about its ability to continue as a going concern no longer exists.

Whereas "these plans have not alleviated the substantial doubt" (Car-Mart) is no alleviation: the
doubt stands. One alleviation and the whole 10-K is :class:`NotFound`, ``alleviated`` set, whatever
else it says. Its other sentences are then the history of a doubt now gone, and some read as
statements on their own: Solo Brands reprints its former auditor's report on 2024, going-concern
paragraph included ("...has stated that substantial doubt exists about the Company's ability to
continue as a going concern"), and Power Solutions' tax note says "Through March 31, 2025, the
Company maintained a full valuation allowance ... including cumulative losses and substantial doubt
about its ability to continue as a going concern."

**Why so strict.** A false warning removes a healthy company from the list, and a real doubt is
never written once: the auditor's paragraph, the note on liquidity, the risk factor and MD&A each
state it, most in the auditing standard's words ("...that raise substantial doubt about its ability
to continue as a going concern"). So a sentence that is merely ambiguous can be passed over at
little cost. Of the fourteen 10-Ks read to set the rule (the fixtures' README), each of the six
with the auditor's doubt keeps at least four statements; the four clean ones have none; the four
that say the doubt was alleviated are cleared by it.

**Known limits.**
- Only the primary document is read. A company that files its annual report as exhibit 13 keeps its
  auditor's report there, and only its risk factors and MD&A are read.
- A former auditor's going-concern paragraph on earlier years, reprinted, is a statement unless the
  10-K says the doubt was alleviated. The warning links the document, where the date shows.
- A page number or a running header between the halves of a sentence ends it there: fewer
  statements, never a false one.
"""

from __future__ import annotations

import html
import re
from collections.abc import Iterator
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict, Field

from trading_agent.fetch import Fetcher, FetchError, RateRefused, Refused

# A 10-K's primary document is a few megabytes, tens for the largest. Larger is not a 10-K's text,
# and parsing it would cost the selection's memory (sad §7) for nothing.
MAX_BYTES: Final = 50_000_000
# The Findings tab shows the sentence, cut to about this many characters around the doubt.
MAX_SENTENCE: Final = 300
# Where EDGAR keeps a filing's documents: nothing else is fetched as a 10-K.
_EDGAR_DOCUMENT = re.compile(r"^https://www\.sec\.gov/Archives/edgar/data/\d+/\d{18}/[^/?#\s]+$")
_URL = r"^https://\S+$"

Kind = Literal["fetch", "missing", "size", "content"]
# The SEC's answers that say the document is not there, rather than that the SEC failed (t11).
_MISSING: Final = frozenset({404, 410})


class Found(BaseModel):
    """The 10-K states doubt about the company continuing as a going concern."""

    model_config = ConfigDict(frozen=True)

    outcome: Literal["found"] = "found"
    url: str = Field(pattern=_URL, description="The document")
    sentence: str = Field(
        min_length=1,
        max_length=MAX_SENTENCE,
        description="The first sentence that states it, cut to about 300 characters",
    )


class NotFound(BaseModel):
    """No sentence of the 10-K states the doubt, or one says it was alleviated."""

    model_config = ConfigDict(frozen=True)

    outcome: Literal["not_found"] = "not_found"
    url: str = Field(pattern=_URL, description="The document")
    alleviated: bool = Field(
        default=False, description="The document says the doubt was alleviated"
    )


class Unreadable(BaseModel):
    """The 10-K could not be read: the SEC gave no document, it was too large, or it is not text."""

    model_config = ConfigDict(frozen=True)

    outcome: Literal["unreadable"] = "unreadable"
    url: str = Field(pattern=_URL, description="The document asked for")
    kind: Kind = Field(
        description=(
            "fetch: no answer from the SEC; missing: the SEC says there is no such document "
            "(404, 410); size: over the limit; content: no text in it"
        )
    )
    reason: str = Field(min_length=1)


Reading = Found | NotFound | Unreadable


def check(fetcher: Fetcher, url: str, *, max_bytes: int = MAX_BYTES) -> Reading:
    """The 10-K at ``url``, an EDGAR document, fetched from the SEC and read by
    :func:`read_document`.

    What stops it being read is :class:`Unreadable`, never raised: the SEC answering that the
    document is not there, 404 or 410 (``missing``, the document's, t11); any other
    :class:`FetchError` (``fetch`` — whether a source failing mid-way fails the selection is the
    caller's rule, sad §6); a body of more than ``max_bytes`` (``size``); or no text
    (``content``). The body is held whole before its size is known, as :meth:`Fetcher.get`
    returns it: the limit bounds the parse. Raises ValueError for a URL that is not an EDGAR document's, which no 10-K has.
    """
    if not _EDGAR_DOCUMENT.match(url):
        raise ValueError(f"not an EDGAR document: {url!r}")
    if max_bytes < 1:
        raise ValueError(f"max_bytes is at least 1: {max_bytes}")
    try:
        fetched = fetcher.get(url)
    except Refused as exc:
        # A refusal for rate is the SEC's own trouble, as every other failure is.
        missing = exc.status in _MISSING and not isinstance(exc, RateRefused)
        return Unreadable(url=url, kind="missing" if missing else "fetch", reason=exc.reason)
    except FetchError as exc:
        return Unreadable(url=url, kind="fetch", reason=exc.reason)
    if len(fetched.body) > max_bytes:
        return Unreadable(
            url=url,
            kind="size",
            reason=f"{len(fetched.body):,} bytes, more than the {max_bytes:,} allowed",
        )
    return read_document(fetched.body, fetched.content_type, fetched.url)


def read_document(body: bytes, content_type: str | None, url: str) -> Reading:
    """Whether the 10-K ``body``, served as ``content_type`` from ``url``, states doubt about the
    company continuing as a going concern, by the module's rule."""
    if not _is_text(content_type):
        return Unreadable(url=url, kind="content", reason=f"not a text document: {content_type}")
    text = document_text(body, content_type)
    if not text:
        return Unreadable(url=url, kind="content", reason="no text in the document")
    if _alleviated(text):
        return NotFound(url=url, alleviated=True)
    statements = list(_statements(text))
    if not statements:
        return NotFound(url=url)
    # Shown: the first in the present tense — "raise substantial doubt", "there is substantial
    # doubt", "substantial doubt exists" — else the first. A risk factor's past tense ("raised") reads
    # as history on the tab, where the auditor's words do not.
    sentence, at, until = next((s for s in statements if _PRESENT.search(s[0])), statements[0])
    return Found(url=url, sentence=_trim(sentence, at, until))


def _statements(text: str) -> Iterator[tuple[str, int, int]]:
    """Each sentence of ``text`` that states the doubt, with where "substantial doubt" is in it."""
    for doubt in _DOUBT.finditer(text):
        begin, end = _sentence(text, doubt.start(), doubt.end())
        if not _near_going_concern(text, doubt.start(), doubt.end(), begin, end):
            continue
        if _excluded(text[begin : doubt.start()], text[doubt.end() : end], text[begin:end]):
            continue
        # One line: a sentence that a page broke runs on over the break.
        yield text[begin:end].replace("\n", " "), doubt.start() - begin, doubt.end() - begin


# --- The text ---------------------------------------------------------------------------------

# Dropped with everything inside: never shown, or (the XBRL header) shown to no reader.
_DROPPED = re.compile(r"<(script|style|head|ix:header)\b[^>]*>.*?</\1\s*>", re.I | re.S)
_COMMENT = re.compile(r"<!--.*?-->|<!\[CDATA\[.*?\]\]>", re.S)
_TAG = re.compile(r"</?([A-Za-z][\w:.-]*)[^<>]*>|<[!?][^<>]*>")
# Tags a browser runs into the text around them: dropped without a space, so "sub<b>stan</b>tial"
# stays one word. Every other tag, unknown ones included, separates what is on either side.
_INLINE = frozenset(
    {
        "a", "abbr", "b", "big", "cite", "code", "del", "em", "font", "i", "ins", "kbd", "mark",
        "q", "s", "samp", "small", "span", "strike", "strong", "sub", "sup", "tt", "u", "var",
        "ix:continuation", "ix:exclude", "ix:footnote", "ix:nonfraction", "ix:nonnumeric",
    }
)  # fmt: skip
# The soft hyphen and the zero-width characters, which split a word without showing.
_INVISIBLE = re.compile(r"[\u00ad\u200b\u200c\u200d\u2060\ufeff]")
# Where a block tag stood, until the text is laid out: a character no 10-K's text holds.
_BLOCK = "\u2029"
# Whitespace within a block \u2014 line breaks in the source included, which a browser shows as
# spaces \u2014 and whitespace holding a block's end.
_SPACE = re.compile(r"[^\S\u2029]+")
_BLOCK_GAP = re.compile(r"\s*\u2029\s*")
# A charset as a content type or a <meta> declares it, or an XML declaration's encoding.
_DECLARED = re.compile(
    rb"""charset\s*=\s*["']?([\w.:-]+)|<\?xml[^>]*?encoding\s*=\s*["']([\w.:-]+)""", re.I
)
_TEXT_TYPES = frozenset({"application/xhtml+xml", "application/xml"})


def document_text(body: bytes, content_type: str | None = None) -> str:
    """What a reader of the document sees: a line for each block — a paragraph, a heading, a
    table cell — with its whitespace collapsed (see the module's docstring)."""
    raw = _decode(body, content_type).replace(_BLOCK, " ")
    raw = _COMMENT.sub(" ", raw)
    raw = _DROPPED.sub(" ", raw)
    raw = _TAG.sub(lambda tag: "" if (tag.group(1) or "").lower() in _INLINE else _BLOCK, raw)
    text = _SPACE.sub(" ", _INVISIBLE.sub("", html.unescape(raw)))
    return _BLOCK_GAP.sub("\n", text).strip()


def _is_text(content_type: str | None) -> bool:
    if content_type is None:
        return True
    mime = content_type.split(";", 1)[0].strip().lower()
    return mime.startswith("text/") or mime in _TEXT_TYPES


def _decode(body: bytes, content_type: str | None) -> str:
    """The body in the charset its content type or its own head declares, else UTF-8, else
    Windows-1252, the older EDGAR documents' — which decodes anything."""
    declared = _DECLARED.search(content_type.encode("ascii", "replace")) if content_type else None
    declared = declared or _DECLARED.search(body[:4096])
    names = [(declared.group(1) or declared.group(2)).decode("ascii")] if declared else []
    for name in [*names, "utf-8"]:
        try:
            return body.decode(name)
        except (LookupError, UnicodeDecodeError):
            continue
    return body.decode("cp1252", errors="replace")


# --- Sentences --------------------------------------------------------------------------------

# How far a sentence reaches either way at most: a table read as text has no full stops.
_REACH = 1_000
# A sentence ends at a full stop, a question or an exclamation mark, closing quotes or brackets,
# then a space and a capital or a digit; at a block's end, a heading's, when the next block begins
# with a capital or a digit (one that begins in lower case continues a sentence a page broke); and
# a bullet begins a new one.
_START = r"(?=[\"'“‘(\[]?[A-Z0-9])"
_SENTENCE_END = re.compile(rf"[.!?][\"'”’)\]]*\s+{_START}|\n{_START}|[•●▪◦]")
# A full stop that ends an abbreviation, not a sentence: "U.S.", "Note B.", "Inc.", "No. 4".
_ABBREVIATION = re.compile(
    r"(?:\b(?:[A-Za-z]\.)*[A-Za-z]|\b(?:Inc|Corp|Co|Ltd|No|Nos|Mr|Ms|Mrs|Dr|St|Jr|Sr|vs|approx))$"
)


def _sentence(text: str, start: int, end: int) -> tuple[int, int]:
    """Where the sentence holding ``text[start:end]`` begins and ends."""
    begin = max(0, start - _REACH)
    for found in _SENTENCE_END.finditer(text, begin, min(len(text), start + 2)):
        if found.end() <= start and not _abbreviation(text, found.start()):
            begin = found.end()
    finish = min(len(text), end + _REACH)
    for found in _SENTENCE_END.finditer(text, end, finish):
        if not _abbreviation(text, found.start()):
            finish = found.start() + (1 if text[found.start()] in ".!?" else 0)
            break
    return begin, finish


def _abbreviation(text: str, at: int) -> bool:
    return text[at] == "." and _ABBREVIATION.search(text, max(0, at - 12), at) is not None


def _near_going_concern(text: str, start: int, end: int, begin: int, finish: int) -> bool:
    """Whether "substantial doubt" at ``text[start:end]``, in the sentence ``text[begin:finish]``,
    is about a going concern: named in the sentence, or near it when the sentence says
    "continue"."""
    if _GOING_CONCERN.search(text, begin, finish):
        return True
    if "continu" not in text[begin:finish].lower():
        return False
    return _GOING_CONCERN.search(text, max(0, start - _NEAR), end + _NEAR) is not None


def _trim(sentence: str, at: int, until: int) -> str:
    """``sentence`` cut to at most :data:`MAX_SENTENCE` characters, whole words, around the doubt
    at ``sentence[at:until]`` and, when it fits, the going concern it is about; "…" where cut."""
    if len(sentence) <= MAX_SENTENCE:
        return sentence
    room = MAX_SENTENCE - 2  # for the two marks
    lo, hi = at, until
    for concern in _GOING_CONCERN.finditer(sentence):
        if max(hi, concern.end()) - min(lo, concern.start()) <= room:
            lo, hi = min(lo, concern.start()), max(hi, concern.end())
            break
    start = max(0, lo - (room - (hi - lo)) // 2)
    end = min(len(sentence), start + room)
    start = max(0, end - room)
    if start > 0 and (space := sentence.find(" ", start, lo)) != -1:
        start = space + 1
    if end < len(sentence) and (space := sentence.rfind(" ", hi, end)) != -1:
        end = space
    cut = sentence[start:end].strip()
    return ("…" if start > 0 else "") + cut + ("…" if end < len(sentence) else "")


# --- The rule ---------------------------------------------------------------------------------

_DOUBT = re.compile(r"substantial\s+doubts?", re.I)
_GOING_CONCERN = re.compile(r"going[\s-]+concern", re.I)
_NEAR = 400
# The words that speak of the doubt going: a sentence with one is no statement of it.
_ALLEVIATION_WORD = re.compile(
    r"\b(?:alleviat\w*|no\s+longer|remov(?:al|ed?|es|ing)|resolv\w*|eliminat\w*)\b", re.I
)
# The doubt itself gone: the word right before it — "these plans alleviate the substantial doubt",
# "the removal of substantial doubt" — or after it in its sentence, "substantial doubt about ...
# has been alleviated", "... no longer exists". The words in the gap are judged too.
_ALLEVIATED = re.compile(
    r"\b(?:alleviat\w*|remov(?:al|ed?|es|ing)|eliminat\w*|resolv\w*)\s+(?:of\s+)?"
    r"(?:(?:the|that|such|this|any)\s+)?(?:substantial\s+)?doubts?\b"
    r"|\bsubstantial\s+doubts?\b(?P<gap>[^.;\n]{0,150}?)"
    r"(?:\b(?:has|have|had|was|were|is|are)\s+(?:been\s+)?(?:alleviated|removed|eliminated"
    r"|resolved)|\bno\s+longer\s+(?:exists?|existed|present|appl(?:y|ies|ied)|remains?))\b",
    re.I,
)

# Matched against lower-cased text with the typographer's apostrophe made plain.
_NEGATION = re.compile(
    r"\b(?:no(?!\.?\s*\d)|not|never|neither|nor|none|nothing|without|cannot|absence)\b|n't\b"
)
_NEGATION_AFTER = re.compile(r"\b(?:not|never|no\s+longer)\b|n't\b")
_MODAL = re.compile(r"\b(?:could|may(?!\s+\d)|might|would|will|can|shall|should|must)\b")
_CONDITION = re.compile(
    r"\b(?:if|unless|whether|when|whenever|absent|assuming|any|potential|potentially|possible"
    r"|possibly|possibility|in\s+the\s+event|risk\s+that|risk\s+of)\b"
)
_CONDITION_AFTER = re.compile(r"\b(?:if|unless|whether)\b")
_PAST = re.compile(
    r"\b(?:previously|formerly|historically|in\s+the\s+past|prior\s+to|prior\s+(?:fiscal\s+)?"
    r"(?:years?|periods?)|had\s+(?:raised|been|existed|expressed|included|concluded|determined"
    r"|disclosed))\b"
)
_SOMEONE_ELSE = re.compile(
    r"\b(?:customers?|clients?|tenants?|lessees?|operators?|borrowers?|counterpart(?:y|ies)"
    r"|investees?|equity\s+method|suppliers?|vendors?|licensees?|franchisees?|distributors?"
    r"|partners?|joint\s+ventures?|issuers?|obligors?|guarantors?|sellers?|acquirees?"
    r"|acquired\s+(?:compan(?:y|ies)|business(?:es)?|entit(?:y|ies))|predecessors?"
    r"|portfolio\s+compan(?:y|ies)|subsidiar(?:y|ies)|affiliates?|parent)\b"
)
# An aside closed before the doubt — "its business, which may be necessary to permit ..., is
# uncertain and raises substantial doubt" (an auditor's words) — governs nothing after it.
_ASIDE = re.compile(r",\s+which\s[^,]*,")
# What makes "alleviate" no conclusion that the doubt is gone: a negation, or one of these.
_ALLEVIATION_DOUBTED = re.compile(
    r"\b(?:if|unless|whether|in\s+the\s+event|assuming|absent|risks?|could|may(?!\s+\d)|might)\b"
)
_NOT_GONE = (_NEGATION, _ALLEVIATION_DOUBTED)
_PURPOSE = re.compile(r"(\w+)\s+to\s*$")
_CONCLUSION = frozenset({"sufficient", "enough", "adequate", "adequately"})
# A clause after the doubt ends at the first of these.
_CLAUSE_END = re.compile(r"[,;:]")
_CLAUSE_REACH = 200
# The statement shown is one of these when there is one.
_PRESENT = re.compile(
    r"\braises?\s+substantial\s+doubt|\bthere\s+is\s+substantial\s+doubt"
    r"|substantial\s+doubt\s+exists",
    re.I,
)

Exclusion = Literal["negated", "hypothetical", "past", "someone else's", "going"]


def _plain(text: str) -> str:
    return text.lower().replace("’", "'")


def _clause(after: str) -> str:
    """What follows the doubt in its clause: up to a comma, a semicolon or a colon."""
    cut = _CLAUSE_END.search(after, 0, _CLAUSE_REACH)
    return after[: cut.start() if cut else _CLAUSE_REACH]


def _excluded(before: str, after: str, sentence: str) -> Exclusion | None:
    """Which of the five kinds makes "substantial doubt", with ``before`` and ``after`` it in its
    ``sentence``, not a statement of the doubt; None when it is one."""
    before = _ASIDE.sub(" ", _plain(before))
    clause, sentence = _plain(_clause(after)), _plain(sentence)
    if _NEGATION.search(before) or _NEGATION_AFTER.search(clause):
        return "negated"
    if (
        _MODAL.search(before)
        or _CONDITION.search(before)
        or _MODAL.search(clause)
        or _CONDITION_AFTER.search(clause)
    ):
        return "hypothetical"
    if _PAST.search(before):
        return "past"
    if _SOMEONE_ELSE.search(sentence):
        return "someone else's"
    if _ALLEVIATION_WORD.search(sentence):
        return "going"
    return None


def _alleviated(text: str) -> bool:
    """Whether a sentence of ``text`` says the doubt was alleviated (see the module's docstring)."""
    for gone in _ALLEVIATED.finditer(text):
        begin, end = _sentence(text, gone.start(), gone.end())
        if not _near_going_concern(text, gone.start(), gone.end(), begin, end):
            continue
        before = _ASIDE.sub(" ", _plain(text[begin : gone.start()]))
        gap = _plain(gone.group("gap") or "")
        if any(rule.search(words) for rule in _NOT_GONE for words in (before, gap)):
            continue
        purpose = _PURPOSE.search(before)
        if purpose is not None and purpose.group(1) not in _CONCLUSION:
            continue
        if _NEGATION_AFTER.search(_plain(_clause(text[gone.end() : end]))):
            continue
        return True
    return False
