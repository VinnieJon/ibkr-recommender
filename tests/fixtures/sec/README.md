# Recorded SEC responses

Real responses from the SEC, recorded by Iter 4 t08 on 2026-10-12 through the project's own HTTP
client (`trading_agent.fetch`), so with the contact address the SEC asks for. The responses never
echo the request, so the address appears in none of them. They are public records; real names in
them are the exception `data-model.md` § Test fixtures allows for recorded responses.

| File | Fetched from | Status | What it shows |
|---|---|---|---|
| `data-sets-page.html` | `https://www.sec.gov/data-research/sec-markets-data/insider-transactions-data-sets` | 200, `text/html` | Unedited. Links 83 quarters, 2006Q1-2026Q3. The two newest live under `/files/datastandardsinnovation/`, the rest under `/files/structureddata/` |
| `2026q3_form345-cut.zip` | `https://www.sec.gov/files/datastandardsinnovation/data/insider-transactions-data-sets/2026q3_form345.zip` | 200, `application/octet-stream` | **Cut down**, see below |
| `0001193125-26-409127.hdr.sgml` | `https://www.sec.gov/Archives/edgar/data/1468748/000119312526409127/0001193125-26-409127.hdr.sgml` | 200, `text/sgml` | Unedited. A joint filing's header: six reporting owners, `ACCEPTANCE-DATETIME` 20260930163111 — Eastern time, 20:31:11 UTC by the SEC's own JSON for the same filing |
| `0001193125-26-407271.hdr.sgml` | `…/data/849145/000119312526407271/…` | 200, `text/sgml` | Unedited. Accepted 16:00:03 New York time: three seconds after the close |
| `0001493152-26-043251.hdr.sgml` | `…/data/1560258/000149315226043251/…` | 200, `text/sgml` | Unedited. A 4/A accepted at 08:43:04, before the open |

## The cut quarter

The real 2026Q3 zip is 8.7 MB. The fixture keeps its eight tab-separated tables with their header
rows, and of their data rows only those of nine filings, byte for byte. The readme and metadata
files are left out. The nine filings, chosen for what each shows:

| Accession | Shows |
|---|---|
| `0001193125-26-409127` | A joint filing: six owners, every one a director "by deputization"; 22 purchase lines, listed in the table in another order than the Form 4's |
| `0000947871-26-000910` | Three purchases among eight conversions, so the lines are numbered among every code; bought in the issuer's IPO |
| `0001193125-26-407271` | One director's purchase, with footnotes on its coding, its price and its ownership |
| `0001193125-26-396890` | A director and officer: one purchase in June, three sales in September |
| `0001493152-26-043251` | A 4/A by an officer, with a note on the holding after the purchase about "restricted stock units … consisting of" |
| `0001045463-26-000018` | A purchase by an owner of more than 10% who is neither director nor officer |
| `0002092936-26-000006` | An officer's sale, and nothing else |
| `0001493152-26-035578` | A Form 5 reporting a purchase made in March 2025 |
| `0001193125-26-408652` | A line coded P but marked disposed |

## The daily index (t09)

Recorded on 2026-10-12 the same way, under `daily/`.

| File | Fetched from | What it shows |
|---|---|---|
| `QTR3-index.json` | `https://www.sec.gov/Archives/edgar/daily-index/2026/QTR3/index.json` | Unedited. The quarter's folder: every kind of daily index, 64 days with a `master` index, no weekend |
| `QTR4-index.json` | `…/2026/QTR4/index.json` | Unedited, as of 12 October: 1-9 October. A day not listed — 10 October, a Saturday — answers **403**, not 404 |
| `master.20260930-cut.idx` | `…/2026/QTR3/master.20260930.idx` | **Cut down:** the header, the 23 lines of the seven Form 4s recorded below — the index lists a filing under every party's CIK, the joint filing six times — and three lines of other forms. The real index has 300 Form 4s |
| `master.20260918-cut.idx` | `…/2026/QTR3/master.20260918.idx` | **Cut down:** the header, the 4/A's two lines and one 8-K |
| `<accession>.txt` | `https://www.sec.gov/Archives/edgar/data/<cik>/<accession>.txt` | Unedited. The whole submission: the header with `ACCEPTANCE-DATETIME`, then the ownership document as XML |

The submissions: the joint filing, the conversions with three purchases, the P marked disposed, the
sale and the 10% owner's purchase from the cut quarter above; the 4/A of 18 September from the same;
and two more of 30 September — `0001976408-26-000874`, whose price carries footnotes F3 and F4 that
the quarterly set lists as "F4, F3", and `0000906304-26-000162`, one director's purchase.

All 300 Form 4s of 30 September were also read and compared with the 2026Q3 set: the 149 purchases
match by filing, line, owner, role, date, ticker and footnotes. Only the set's rounding to two
decimals differs (86.72 for the Form 4's 86.7217; 1,532.03 shares for 1,532.034).

## The ticker map and shares outstanding (t10)

Recorded on 2026-10-12 the same way, under `tickers/`.

| File | Fetched from | What it shows |
|---|---|---|
| `company_tickers_exchange-cut.json` | `https://www.sec.gov/files/company_tickers_exchange.json` | **Cut down:** the same `fields`, and of the 10,435 rows of `data` only the 13 of ten companies, in their order: the top three by the SEC's ranking (KESTREL, Apple, Alphabet), Alphabet's four tickers, the fixtures' issuers, one row with no exchange and one OTC. The real map lists 8,017 companies; 1,445 of them under more than one ticker |
| `CIK0001468748-dei-shares.json` | `https://data.sec.gov/api/xbrl/companyconcept/CIK0001468748/dei/EntityCommonStockSharesOutstanding.json` | Unedited. Kodiak's 32 cover-page counts, 2018-2026, each with its cover date (`end`) and filing date (`filed`) |
| `CIK0000849145-dei-shares.json` | `…/CIK0000849145/dei/EntityCommonStockSharesOutstanding.json` | Unedited. Heritage's 62 counts, among them a 10-Q/A and a 10-K/A, and one 10-K filed on 8 March 2021 whose count is dated 31 March 2021 |

A company that reports its count per share class only — Alphabet — has no such concept: the SEC
answers **404**. Of 200 companies drawn from those with a director's or officer's purchase in 2026Q3,
164 have a cover-page count, 9 only a balance-sheet one (`us-gaap:CommonStockSharesOutstanding`),
and 27 neither.

| File | Fetched from | What it shows |
|---|---|---|
| `CIK0001652044-us-gaap-shares.json` | `https://data.sec.gov/api/xbrl/companyconcept/CIK0001652044/us-gaap/CommonStockSharesOutstanding.json` | Unedited, recorded 2026-10-12 for tracker O16. Alphabet's 88 balance-sheet counts from 10-Ks, 10-Qs and one 8-K, each with its period end and filing date; the latest 12.23 billion at 30 June 2026, filed 23 July. Its cover-page concept answered 404 the same day |
