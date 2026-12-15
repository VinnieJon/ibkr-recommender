"""Going concern in the latest 10-K (Candidates t08; PRD AC-05; sad §8 *Warning signs*).

Runs on five real 10-Ks recorded from EDGAR and cut down to the paragraphs that matter, markup and a
small XBRL header kept (tests/fixtures/candidates/tenk/README.md), and on short documents written
here, one per phrasing the rule includes or excludes — most of them sentences from the same 10-Ks.
No network: the fetch runs on recorded answers.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path

import pytest

from trading_agent.candidates import going_concern
from trading_agent.candidates.going_concern import (
    MAX_BYTES,
    MAX_SENTENCE,
    Found,
    NotFound,
    Unreadable,
    check,
    document_text,
    read_document,
)
from trading_agent.config import Settings, build_settings
from trading_agent.fetch import Fetcher, Recorded, Replay

from .conftest import TEST_CONTACT

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "candidates" / "tenk"
HTML = "text/html"
URL = "https://www.sec.gov/Archives/edgar/data/799850/000162828026048191/crmt-20260430.htm"

# Americas Car-Mart, fiscal 2026: the auditor's going-concern paragraph, the note, the risk factor.
CAR_MART = (FIXTURES / "crmt-20260430-cut.htm").read_bytes()
# Riot Platforms, 2025: a risk factor in which a fall in bitcoin "could raise substantial doubt".
RIOT = (FIXTURES / "riot-20251231x10k-cut.htm").read_bytes()
# Willis Towers Watson, 2025: the going-concern policy — "whether", then "no conditions or events".
WTW = (FIXTURES / "wtw-20251231-cut.htm").read_bytes()
# Solo Brands, 2025: "these plans alleviate the substantial doubt", and the former auditor's
# going-concern paragraph on 2024, reprinted.
SOLO = (FIXTURES / "dtc-20251231-cut.htm").read_bytes()
# Power Solutions International, 2025: the doubt "no longer exists"; its tax note tells the history.
PSI = (FIXTURES / "psix-20251231-cut.htm").read_bytes()


def page(*paragraphs: str) -> bytes:
    """A document of ``paragraphs``, one ``<p>`` each, as a 10-K's primary document is served."""
    body = "".join(f"<p><span>{p}</span></p>" for p in paragraphs)
    return f"<html><head><title>10-K</title></head><body>{body}</body></html>".encode()


def read(*paragraphs: str) -> going_concern.Reading:
    return read_document(page(*paragraphs), HTML, URL)


# --- The recorded 10-Ks -----------------------------------------------------------------------


def test_the_auditors_doubt_is_found_with_its_sentence_and_the_document() -> None:
    reading = read_document(CAR_MART, HTML, URL)

    assert isinstance(reading, Found)
    assert reading.url == URL
    # The first statement in the present tense, cut around the doubt to fit the Findings tab.
    assert reading.sentence == (
        '…Resources" in Item 7 of this Annual Report on Form 10-K and in Note B to the Consolidated '
        "Financial Statements in Item 8 of this Annual Report, conditions affecting the Company's "
        "liquidity and capital structure raise substantial doubt about the Company's ability to "
        "continue as a going concern."
    )
    assert len(reading.sentence) <= MAX_SENTENCE


def test_a_risk_factor_saying_the_doubt_could_arise_is_not_found() -> None:
    assert read_document(RIOT, HTML, URL) == NotFound(url=URL)


def test_the_going_concern_policy_of_a_clean_10k_is_not_found() -> None:
    assert read_document(WTW, HTML, URL) == NotFound(url=URL)


def test_a_doubt_the_10k_says_was_alleviated_is_not_found() -> None:
    assert read_document(SOLO, HTML, URL) == NotFound(url=URL, alleviated=True)


def test_the_alleviation_is_what_clears_the_reprinted_auditors_paragraph() -> None:
    # Without "alleviate", the former auditor's paragraph on 2024 reads as a statement on its own.
    reading = read_document(SOLO.replace(b"alleviate", b"address"), HTML, URL)

    assert isinstance(reading, Found)
    assert "has stated that substantial doubt exists" in reading.sentence


def test_a_doubt_that_no_longer_exists_is_not_found() -> None:
    assert read_document(PSI, HTML, URL) == NotFound(url=URL, alleviated=True)


def test_the_history_of_an_alleviated_doubt_alone_reads_as_a_statement() -> None:
    # Power Solutions' tax note: why the document-wide alleviation is needed.
    reading = read(
        "Through March 31, 2025, the Company maintained a full valuation allowance against its "
        "deferred tax assets due to significant negative evidence, about realizability of the "
        "assets, including cumulative losses and substantial doubt about its ability to continue "
        "as a going concern."
    )

    assert isinstance(reading, Found)


# --- The text ---------------------------------------------------------------------------------


def test_entities_are_unescaped_and_whitespace_collapsed() -> None:
    body = (
        b"<p>The Company&#8217;s  ability&nbsp;to&#160;continue &amp; its\n\tplans &rsquo;"
        b"&#x2019; &lt;b&gt;</p>"
    )

    assert document_text(body) == "The Company’s ability to continue & its plans ’’ <b>"


def test_a_soft_hyphen_or_an_inline_tag_inside_a_word_keeps_it_one_word() -> None:
    body = b"<p>sub&shy;stantial <b>dou</b>bt, <font>go</font><span>ing</span> concern</p>"

    assert document_text(body) == "substantial doubt, going concern"


def test_a_block_tag_ends_a_line_and_a_line_break_in_the_source_is_a_space() -> None:
    body = (
        b"<table><tr><td>substantial</td><td> doubt </td></tr></table>raise<br/>it"
        b"<div>x\r\n  y</div>"
    )

    assert document_text(body) == "substantial\ndoubt\nraise\nit\nx y"


def test_a_heading_is_not_read_into_the_sentence_under_it() -> None:
    reading = read(
        "Risks Related to Our Liquidity",
        "There is substantial doubt about our ability to continue as a going concern.",
    )

    assert isinstance(reading, Found)
    assert reading.sentence == (
        "There is substantial doubt about our ability to continue as a going concern."
    )


def test_a_sentence_a_page_broke_runs_on_over_the_break() -> None:
    # The block after the break begins in lower case: the same sentence goes on.
    reading = read(
        "These conditions raise substantial doubt about its",
        "ability to continue as a going concern.",
    )

    assert isinstance(reading, Found)
    assert reading.sentence == (
        "These conditions raise substantial doubt about its ability to continue as a going concern."
    )


def test_scripts_styles_comments_and_the_head_are_dropped_with_their_content() -> None:
    hidden = (
        "These conditions raise substantial doubt about its ability to continue as a going concern."
    )
    body = (
        f"<html><head><title>{hidden}</title></head><body><script>var s = '{hidden}';</script>"
        f"<style>p {{ content: '{hidden}'; }}</style><!-- {hidden} --><p>Item 1.</p></body></html>"
    ).encode()

    assert document_text(body) == "Item 1."
    assert read_document(body, HTML, URL) == NotFound(url=URL)


def test_the_hidden_xbrl_header_is_dropped_and_inline_facts_keep_their_text() -> None:
    body = (
        b"<?xml version='1.0' encoding='ASCII'?><html xmlns:ix='http://www.xbrl.org/2013/inlineXBRL'>"
        b"<body><div style='display:none'><ix:header><ix:hidden><ix:nonNumeric name='dei:X'>"
        b"These conditions raise substantial doubt about the Company's ability to continue as a "
        b"going concern.</ix:nonNumeric></ix:hidden></ix:header></div>"
        b"<div>The rate was <ix:nonFraction name='us-gaap:Rate' scale='-2'>21.0</ix:nonFraction>%"
        b" in 2025.</div></body></html>"
    )

    assert document_text(body, HTML) == "The rate was 21.0% in 2025."
    assert read_document(body, HTML, URL) == NotFound(url=URL)


def test_prose_tagged_as_an_inline_xbrl_text_block_is_read() -> None:
    body = (
        b"<html><body><ix:nonNumeric name='us-gaap:SubstantialDoubtAboutGoingConcernTextBlock'>"
        b"Liquidity and Going Concern</ix:nonNumeric><ix:continuation id='c-1'><div><span>These "
        b"conditions collectively raise substantial doubt about the Company's ability to continue "
        b"as a going concern.</span></div></ix:continuation></body></html>"
    )

    reading = read_document(body, HTML, URL)

    assert isinstance(reading, Found)
    assert reading.sentence.startswith("These conditions collectively raise substantial doubt")


@pytest.mark.parametrize(
    ("body", "content_type", "text"),
    [
        # Windows-1252, as older EDGAR documents are: 0x92 is its closing quote.
        (b"<p>the Company\x92s ability</p>", HTML, "the Company’s ability"),
        # The charset the answer declares wins over a guess.
        ("<p>café</p>".encode("latin-1"), "text/html; charset=ISO-8859-1", "café"),
        # As does a <meta> in the document itself.
        (
            "<meta charset='iso-8859-1'><p>café</p>".encode("latin-1"),
            HTML,
            "café",
        ),
        # A charset no codec knows falls back to UTF-8.
        ("<p>café</p>".encode(), "text/html; charset=x-unknown", "café"),
        # Plain text, as a 10-K filed in ASCII is, reads as it is.
        (
            b"ITEM 1A. RISK FACTORS\n\nOur losses   continue.",
            "text/plain",
            "ITEM 1A. RISK FACTORS Our losses continue.",
        ),
    ],
)
def test_the_body_is_decoded_as_declared_or_guessed(
    body: bytes, content_type: str, text: str
) -> None:
    assert document_text(body, content_type) == text


def test_a_document_that_is_not_text_is_unreadable() -> None:
    reading = read_document(b"%PDF-1.7", "application/pdf", URL)

    assert reading == Unreadable(
        url=URL, kind="content", reason="not a text document: application/pdf"
    )


def test_a_document_without_text_is_unreadable() -> None:
    reading = read_document(b"<html><body><div><img src='a.jpg'/></div></body></html>", HTML, URL)

    assert reading == Unreadable(url=URL, kind="content", reason="no text in the document")


@pytest.mark.parametrize(
    "content_type", [None, "application/xhtml+xml", "TEXT/HTML; charset=utf-8"]
)
def test_xhtml_and_an_answer_without_a_content_type_are_read(content_type: str | None) -> None:
    body = page(
        "These conditions raise substantial doubt about its ability to continue as a going concern."
    )

    assert isinstance(read_document(body, content_type, URL), Found)


# --- The rule: statements ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "paragraphs",
    [
        # The auditing standard's words (Car-Mart's auditor, Chicago Rivet's, and the like).
        [
            "These conditions raise substantial doubt about the Company's ability to continue as a going concern."
        ],
        [
            "Based on this evaluation, we concluded that substantial doubt exists regarding our ability to continue as a going concern."
        ],
        [
            "Therefore, there is substantial doubt about the Company's ability to continue as a going concern within one year."
        ],
        # Car-Mart's auditor: the aside's "may" governs nothing about the doubt.
        [
            "The Company's ability to achieve the foregoing elements of its business, which may be "
            "necessary to permit the realization of assets and satisfaction of liabilities in the "
            "ordinary course of business, is uncertain and raises substantial doubt about its "
            "ability to continue as a going concern."
        ],
        # Under a heading: the sentence says "continue", and "going concern" is 400 characters away.
        [
            "Liquidity and Going Concern",
            "The Company has incurred recurring losses. These factors raise substantial doubt about "
            "the Company's ability to continue.",
        ],
        # "May 31" is a date, and "No. 4" a number.
        [
            "As of May 31, 2026, these conditions raise substantial doubt about its ability to continue as a going concern."
        ],
        [
            "Under Amendment No. 4, these conditions raise substantial doubt about its ability to continue as a going concern."
        ],
        # "U.S." does not end the sentence.
        [
            "Our U.S. operations raise substantial doubt about our ability to continue as a going concern."
        ],
    ],
)
def test_a_statement_of_the_doubt_is_found(paragraphs: Sequence[str]) -> None:
    assert isinstance(read(*paragraphs), Found)


def test_the_sentence_shown_is_one_in_the_present_tense_when_there_is_one() -> None:
    reading = read(
        "Our losses raised substantial doubt about our ability to continue as a going concern.",
        "There is substantial doubt about our ability to continue as a going concern.",
    )

    assert isinstance(reading, Found)
    assert reading.sentence == (
        "There is substantial doubt about our ability to continue as a going concern."
    )


def test_otherwise_the_first_statement_is_shown() -> None:
    reading = read(
        "Our losses raised substantial doubt about our ability to continue as a going concern.",
        "Our auditors expressed substantial doubt about our ability to continue as a going concern.",
    )

    assert isinstance(reading, Found)
    assert reading.sentence.startswith("Our losses raised")


def test_a_long_sentence_is_cut_around_the_doubt_in_whole_words() -> None:
    padding = " ".join(f"word{n}" for n in range(80))
    sentence = (
        f"As discussed in Note 2, {padding}, these conditions raise substantial doubt about the "
        f"Company's ability to continue as a going concern, {padding}."
    )

    reading = read(sentence)

    assert isinstance(reading, Found)
    shown = reading.sentence
    assert len(shown) <= MAX_SENTENCE
    assert shown.startswith("…") and shown.endswith("…")
    assert (
        "raise substantial doubt about the Company's ability to continue as a going concern"
        in shown
    )
    # Whole words: every word shown is one of the sentence's.
    words = set(sentence.replace(",", " ").split())
    assert all(w in words for w in shown.strip("…").replace(",", " ").split())


def test_a_long_sentence_ending_near_the_doubt_is_cut_at_its_start_only() -> None:
    padding = " ".join(f"word{n}" for n in range(80))
    sentence = (
        f"{padding} raise substantial doubt about its ability to continue as a going concern."
    )

    reading = read(sentence)

    assert isinstance(reading, Found)
    assert reading.sentence.startswith("…")
    assert reading.sentence.endswith("as a going concern.")


# --- The rule: what is not a statement --------------------------------------------------------


@pytest.mark.parametrize(
    "sentence",
    [
        # 1. Negated (Willis Towers Watson; Hims & Hers; the plainer forms).
        "Management has concluded that there are no conditions or events, considered in the "
        "aggregate, that raise substantial doubt about our ability to continue as a going concern.",
        "Management considers that there are no conditions or events in the aggregate that raise "
        "substantial doubt about the entity's ability to continue as a going concern.",
        "There is no substantial doubt about the Company's ability to continue as a going concern.",
        "We don't believe there is substantial doubt about our ability to continue as a going concern.",
        "Substantial doubt about our ability to continue as a going concern does not exist.",
        # 2. Hypothetical (Riot; LivaNova; GoPro; the policy; conditions after the doubt).
        "Any sustained decline in the value of bitcoin could materially and adversely affect our "
        "business, and could raise substantial doubt about our ability to continue as a going concern.",
        "In addition, future unanticipated large liability claims may raise substantial doubt about "
        "LivaNova’s ability to continue as a going concern.",
        "If we are unable to raise additional capital, there is substantial doubt about our ability "
        "to continue as a going concern.",
        "When substantial doubt exists, management evaluates the mitigating effect of its plans on "
        "the entity's ability to continue as a going concern.",
        "Management evaluates whether there are conditions or events that raise substantial doubt "
        "about our ability to continue as a going concern.",
        "Substantial doubt about our ability to continue as a going concern could arise.",
        "There is substantial doubt about our ability to continue as a going concern if we breach "
        "our covenants.",
        # 3. Past (Microvast).
        "In prior periods, we disclosed that substantial doubt as to our ability to continue as a "
        "going concern existed due to liquidity constraint and recurring operating losses.",
        "Previously, these conditions raised substantial doubt about our ability to continue as a "
        "going concern.",
        # 4. Someone else's.
        "One of our largest customers disclosed that there is substantial doubt about its ability "
        "to continue as a going concern.",
        "Our tenant's auditor expressed substantial doubt about its ability to continue as a going "
        "concern.",
        # 5. About its alleviation.
        "Management's plans to alleviate the substantial doubt about our ability to continue as a "
        "going concern include a sale of assets.",
        "As a result, substantial doubt about our ability to continue as a going concern, within "
        "one year, has not been alleviated.",
        # Not about a going concern.
        "There is substantial doubt as to the collectability of the note receivable.",
        "Going concern. There is substantial doubt as to the collectability of the note receivable.",
    ],
)
def test_a_sentence_that_does_not_state_the_doubt_is_not_found(sentence: str) -> None:
    assert read(sentence) == NotFound(url=URL)


# --- The rule: alleviated ---------------------------------------------------------------------

RAISED = (
    "These conditions raised substantial doubt about our ability to continue as a going concern."
)


@pytest.mark.parametrize(
    "alleviation",
    [
        # Solo Brands; Microvast; Momentus; Power Solutions.
        "Accordingly, management believes these plans alleviate the substantial doubt about the "
        "Company's ability to continue as a going concern.",
        "The Company has concluded it is probable that the execution of these plans will alleviate "
        "the substantial doubt about the Company's ability to continue as a going concern.",
        "Management determined that the mitigating effect of its plans sufficiently alleviates the "
        "substantial doubt about the Company's ability to continue as a going concern.",
        "Due to the successful refinancing of its debt, the Company concluded that substantial "
        "doubt about its ability to continue as a going concern no longer exists.",
        "The valuation allowance decreased following the Company's removal of substantial doubt "
        "about its ability to continue as a going concern.",
        "As a result, substantial doubt about the Company's ability to continue as a going concern "
        "has been alleviated.",
        # A conclusion, not a purpose.
        "Management determined that its plans are sufficient to alleviate the substantial doubt "
        "about the Company's ability to continue as a going concern.",
    ],
)
def test_a_doubt_said_to_be_alleviated_clears_the_document(alleviation: str) -> None:
    assert read(RAISED, alleviation) == NotFound(url=URL, alleviated=True)


@pytest.mark.parametrize(
    "not_an_alleviation",
    [
        # Car-Mart; GoPro; the purposes and the conditions.
        "These plans have not alleviated the substantial doubt about the Company's ability to "
        "continue as a going concern.",
        "We have evaluated whether the plans described above are sufficient to alleviate the "
        "substantial doubt about our ability to continue as a going concern.",
        "Management has developed plans intended to alleviate the substantial doubt about our "
        "ability to continue as a going concern.",
        "If our plans alleviate the substantial doubt about our ability to continue as a going "
        "concern, we will say so.",
        "There can be no assurance that our plans will alleviate the substantial doubt about our "
        "ability to continue as a going concern.",
        "Management concluded that the alleviation of the substantial doubt about our ability to "
        "continue as a going concern is not probable.",
        "Substantial doubt about our ability to continue as a going concern, if these plans "
        "succeed, is alleviated.",
        # Something else goes, not the doubt.
        "These actions eliminated our term debt, and substantial doubt remains about our ability "
        "to continue as a going concern.",
        "We no longer have access to our credit facility, and substantial doubt exists about our "
        "ability to continue as a going concern.",
        # The words in other senses: without a doubt, or far from any going concern.
        "Our new process eliminates waste and removes a step.",
        "Our new product alleviates doubt among buyers.",
    ],
)
def test_an_alleviation_doubted_or_denied_leaves_the_doubt(not_an_alleviation: str) -> None:
    statement = "There is substantial doubt about our ability to continue as a going concern."

    reading = read(statement, not_an_alleviation)

    assert isinstance(reading, Found)


# --- The fetch --------------------------------------------------------------------------------


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


FetcherFor = Callable[[Recorded | Sequence[Recorded]], tuple[Fetcher, Replay]]


@pytest.fixture
def settings(valid_yaml: Path, env_file: Path) -> Settings:
    return build_settings(valid_yaml, env_file)


@pytest.fixture
def fetcher_for(settings: Settings) -> FetcherFor:
    def _make(answers: Recorded | Sequence[Recorded]) -> tuple[Fetcher, Replay]:
        clock = FakeClock()
        replay = Replay({URL: answers})
        return Fetcher(settings, replay=replay, clock=clock, sleep=clock.sleep), replay

    return _make


def html(body: bytes) -> Recorded:
    return Recorded(body=body, headers={"content-type": HTML})


def test_the_10k_is_fetched_from_the_sec_and_read(fetcher_for: FetcherFor) -> None:
    fetcher, replay = fetcher_for(html(CAR_MART))

    reading = check(fetcher, URL)

    assert isinstance(reading, Found)
    assert reading.url == URL
    assert [seen.url for seen in replay.seen] == [URL]
    assert TEST_CONTACT in replay.seen[0].headers["user-agent"]  # the SEC's own rules


def test_a_document_over_the_limit_is_refused_unread(fetcher_for: FetcherFor) -> None:
    fetcher, _ = fetcher_for(html(CAR_MART))

    reading = check(fetcher, URL, max_bytes=len(CAR_MART) - 1)

    assert reading == Unreadable(
        url=URL,
        kind="size",
        reason=f"{len(CAR_MART):,} bytes, more than the {len(CAR_MART) - 1:,} allowed",
    )


def test_a_document_at_the_limit_is_read(fetcher_for: FetcherFor) -> None:
    fetcher, _ = fetcher_for(html(CAR_MART))

    assert isinstance(check(fetcher, URL, max_bytes=len(CAR_MART)), Found)


def test_the_limit_is_fifty_megabytes() -> None:
    assert MAX_BYTES == 50_000_000


@pytest.mark.parametrize(
    ("answers", "kind", "reason"),
    [
        # The SEC says there is no such document: the document's, not the SEC failing (t11).
        (Recorded(status=404), "missing", "refused with HTTP 404"),
        (Recorded(status=410), "missing", "refused with HTTP 410"),
        (Recorded(status=403), "fetch", "refused with HTTP 403"),
        (Recorded(status=429), "fetch", "refused for rate with HTTP 429"),
        (
            Recorded(fails="network"),
            "fetch",
            "no answer after 5 attempts, the last: ConnectError",
        ),
        (
            [Recorded(status=503), Recorded(status=503), Recorded(status=503)],
            "fetch",
            "no answer after 5 attempts, the last: HTTP 503",
        ),
    ],
)
def test_a_fetch_that_fails_is_unreadable_with_its_reason(
    fetcher_for: FetcherFor, answers: Recorded | Sequence[Recorded], kind: str, reason: str
) -> None:
    fetcher, _ = fetcher_for(answers)

    assert check(fetcher, URL) == Unreadable(url=URL, kind=kind, reason=reason)  # type: ignore[arg-type]


def test_a_fetched_document_that_is_not_text_is_unreadable(fetcher_for: FetcherFor) -> None:
    fetcher, _ = fetcher_for(
        Recorded(body=b"%PDF-1.7", headers={"content-type": "application/pdf"})
    )

    reading = check(fetcher, URL)

    assert isinstance(reading, Unreadable)
    assert reading.kind == "content"


@pytest.mark.parametrize(
    "url",
    [
        "https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany",
        "https://data.sec.gov/submissions/CIK0000799850.json",
        "https://api.tiingo.com/tiingo/daily/crmt",
        "http://www.sec.gov/Archives/edgar/data/799850/000162828026048191/crmt-20260430.htm",
    ],
)
def test_only_an_edgar_document_is_fetched(fetcher_for: FetcherFor, url: str) -> None:
    fetcher, replay = fetcher_for(html(CAR_MART))

    with pytest.raises(ValueError, match="not an EDGAR document"):
        check(fetcher, url)
    assert replay.seen == []


def test_a_limit_below_one_byte_is_refused(fetcher_for: FetcherFor) -> None:
    fetcher, replay = fetcher_for(html(CAR_MART))

    with pytest.raises(ValueError, match="max_bytes"):
        check(fetcher, URL, max_bytes=0)
    assert replay.seen == []
