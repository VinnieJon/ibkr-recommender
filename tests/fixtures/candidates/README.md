# Recorded SEC bulk entries (candidates t04–t07)

Real entries of the SEC's nightly bulk files, downloaded on 2026-10-24 and **cut down** by
`scripts/proofs/candidates_fixtures.py`, which reads them with the agent's own zip reader. No value is
changed: a fact or a filing is kept as filed, or left out. They are public records; real names in
them are the exception `data-model.md` § Test fixtures allows for recorded responses.

| Folder or file | Cut from | Whole file |
|---|---|---|
| `companyfacts/CIK##########.json` | `https://www.sec.gov/Archives/edgar/daily-index/xbrl/companyfacts.zip` | 1.41 GB, 20,501 entries |
| `submissions/CIK##########.json` | `https://www.sec.gov/Archives/edgar/daily-index/bulkdata/submissions.zip` | 1.57 GB, 995,761 entries |
| `company_tickers_exchange-cut.json` | `https://www.sec.gov/files/company_tickers_exchange.json` | 10,429 rows |

The tests pack the entries into zips of their own (`tests/test_sec_bulk_facts.py`), so the reader is
tested on a zip, and read them one by one elsewhere.

## How they are cut

**Facts.** Of each company's entry:
- only the concepts the figures read (`trading_agent.candidates.figures.CONCEPTS`), the debt-like
  and interest tags of the debt rule among them since t07; every other concept is left out, and so
  are each concept's `label` and `description`. The dividend tags candidates-additions t02 added
  (`DIVIDEND_LIKE`) were added on 2026-11-17 by `scripts/proofs/candidates_dividend_fixtures.py`:
  from the SEC's per-company `companyfacts` document (`data.sec.gov/api/xbrl/companyfacts/`, the
  same document the bulk file holds one of per company), cut by these same rules, and only from
  filings the entry's own snapshot holds — filed no later than the latest filing already in it.
  Before adding them, the script cut every concept already in an entry again from that document, to
  the same day, and found it the same but for the SEC's `frame` labels, which move to the latest
  filed fact as later filings come in and which the reader does not read;
- only facts from 10-K, 10-K/A, 10-Q and 10-Q/A filings;
- of the 10-Qs, only those filed from 1 July 2025: the latest 10-Q's year to date and the same span a
  year before are all the figures read of them;
- only periods ending on or after the date in the table below, so each keeps the years its tests
  reach and at least six;
- except the cover-page share counts (`dei:EntityCommonStockSharesOutstanding`), kept whole from
  10-Ks and 10-Qs, so that a stale one is there to be refused.

A fiscal year whose older facts are cut keeps only what the later filings repeat of it. So a
company's figures here differ from the whole file's in its oldest kept years: Monolithic Power, for
one, reports a debt tag before 2019, and here reports none. Its debt is no debt reported either way,
but a debt left unknown would read `NO_TAG` here and `NOT_FOR_PERIOD` in the whole file.

**Submissions.** Of each entry, the fields the reader names — `cik`, `name`, `entityType`, `sic`,
`sicDescription`, `tickers`, `exchanges`, `fiscalYearEnd` — and of `filings.recent` only the rows
filed from 1 October 2024 whose form the universe and the warning signs read: 10-K, 10-K/A, 10-KT,
10-Q, 10-Q/A, 20-F, 20-F/A, 40-F, 40-F/A, 8-K, 8-K/A, NT 10-K, NT 10-Q. Every column of a kept row is
kept, so the parallel arrays stay aligned. `filings.files`, the paged older filings, is emptied.

**The ticker map.** The rows of the companies below, and one OTC row and one with no exchange.

## The companies

| CIK | Ticker | Kept | Kept from | Shows |
|---|---|---|---|---|
| 0000049826 | ITW | facts, submissions | 2014 | A large clean industrial. Net income only as `ProfitLoss` (no `NetIncomeLoss` at all); revenue as `SalesRevenueNet` in 2014–15, `Revenues` in 2016–18, `RevenueFromContract…` since; D&A as `Depreciation` + `AmortizationOfIntangibleAssets` to 2015, `Depreciation` alone after (its amortisation moved to a tag of its own, not in the bulk file); debt as `LongTermDebt` + `CommercialPaper` to 2018, `DebtLongtermAndShorttermCombinedAmount` since. The trailing twelve months on its 10-Q for the half year to 30 June 2026. A dividend payer, under `PaymentsOfDividendsCommonStock` (t02) |
| 0001280452 | MPWR | facts, submissions | 2019 | No debt: no debt tag here at all, nor interest expense, so no debt reported (t07). An 8-K with item 4.02, a restatement, filed 27 February 2026 |
| 0001368622 | AVAV | facts, submissions | 2019-05 | Heavy issuance: the weighted average count from 28.0 million (FY to April 2025) to 49.1 million (to April 2026), paying for an acquisition in stock. Revenue as `RevenueFromContractWithCustomerIncludingAssessedTax` to FY2023, the third tag in order. An 8-K with item 4.02, 22 June 2026. A fiscal year ending 30 April; the trailing twelve months on its first-quarter 10-Q, to 1 August 2026 |
| 0000091142 | AOS | facts, submissions | 2008 | Operating income in 2009 only as pre-tax income + interest expense; revenue as `SalesRevenueGoodsNet` to 2015; capital spending as `PaymentsToAcquireProductiveAssets`, the second tag. Counts per share class alone since 2015, so its last cover-page count, of 5 August 2015, is too old to be its share count |
| 0001056696 | MANH | facts, submissions | 2019 | No debt tag in any year, as filed, and no interest expense: no debt reported (t07). No dividend tag either: no dividend (t02) |
| 0001944048 | KVUE | facts, submissions | all | A spin-off of 2023 with five fiscal years of figures: fewer than six. A 52/53-week year, ending 2 January 2022, 1 January 2023, 31 December 2023, 29 December 2024 and 28 December 2025 |
| 0000815556 | FAST | facts, submissions | 2019 | A two-for-one split in May 2025: the cover count doubles from FY2024 to FY2025 while the weighted average, restated by the FY2025 10-K, does not. The trailing twelve months on a nine-month 10-Q, to 30 September 2026. Dividends under `PaymentsOfDividends`, the second tag (t02) |
| 0001872789 | EMBC | facts, submissions | 2019 | Embecta, t07's failing cases: net debt of 4.1 years of earnings before depreciation, revenue of $1,080.4 million in its year to September 2025 against $1,085.5 million five years before, its margin 2.9 points below its five-year average. Equity below zero, equity and debt above it. Dividends paid of $0.6 million in its quarter to June 2026 against $8.7 million a year before: a cut (t02) |
| 0001781162 | MNTS | facts, submissions | 2019 | Momentus, t07's failing cases: revenue of $1.1 million in 2025; an 8-K with item 4.01, an auditor change, filed 14 August 2026; an NT 10-Q filed 14 November 2025; its weighted average count more than seven times 2024's in 2025 |
| 0000910521 | DECK | facts, submissions | 2019-04 | Deckers: interest expense ($2.5 million in its year to March 2026) and no debt tag since March 2021, so debt unknown under the owner's rule (t07); none of either in its year to March 2022, so no debt reported then |
| 0000049196 | HBAN | submissions | — | A bank, SIC 6021; preferreds and notes beside its common stock on Nasdaq (HBANP, HBANL, HBANM, HBANZ) |
| 0001410636 | AWK | submissions | — | A utility, SIC 4941 |
| 0001648416 | RACE | submissions | — | A foreign filer: 20-F, entity type `other` |
| 0001287750 | ARCC | submissions | — | A business development company with no SIC |
| 0001487326 | OGC | submissions | — | Entity type `other`, no annual report among its recent filings: not operating |
| 0002021728 | CBRS | submissions | — | Operating, listed, and no 10-K yet |
| 0001779372 | — | map rows | — | HeartBeam: the warrant BEATW listed first, the common BEAT second |
| 0001660734 | — | map rows | — | Triton: seven preferreds and no common stock listed |
| 0001067983 | — | map rows | — | Berkshire Hathaway: BRK-B and BRK-A, class letters |
| 0001652044 | — | map rows | — | Alphabet: GOOGL, GOOG and two notes |
| 0000823277 | — | map rows | — | CHS: five preferreds on Nasdaq, no common stock |
