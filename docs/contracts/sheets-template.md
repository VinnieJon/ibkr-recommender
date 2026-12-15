---
status: Draft
owner: "Owner"
updated_at: "2026-12-05"
contract_version: 3
feature: iter6-dashboard
---

# Contract — the spreadsheet template

**Writers:** the hourly cycle, values only, in the ranges below (ADR 0016) · the user, everything
else: formats, formulas, `Mine`, `Rules` · **Readers:** the user; the cycle reads each tab's header
row, `Mine`'s two columns and `Rules`' two cells

Written by t01 before the proof on a development spreadsheet, so that the rows (t07, t14, t15) and
the client (t08) are built against one layout; revised the same day after its review, and again
after the proof (t01's Findings): Positions finds a stock on `Mine` itself, so `Mine` holds the
user's columns only; `KEY()` reads every space Python does; `Trail %` keeps the automatic format;
and the template is a spreadsheet the user copies. A change after the
first cycle on the host is a new `contract_version`, because the user's copy of the template has to
change with it — and the version cell (below) lets the agent tell.

`CLAUDE.md`'s *Sheets layout* still describes the layout planned before Iter 6; this contract
supersedes it, and t17 brings `CLAUDE.md` in line (sad.md §11 O3).

Iter 5 (the candidates feature, t12, 2026-10-24) added three tabs: `Candidates` and `Findings`,
which the agent writes, and `Rules`, which the user keeps. They are new tabs, so no header row of
an existing tab changed and the contract stays at version 1; the user's copy gains the three tabs
and nothing else changes on it (runbook, *The Candidates, Findings and Rules tabs*).

**2026-11-17, candidates-additions drop 1 (t04): a version per tab.** Candidates' header changes —
its growth and dividend columns in place of `Revenue 5y` — and will change again with drop 2. So each
tab now carries its own version in its version cell (candidates-additions sad.md §8): Candidates is
at `template v2`, and every other tab stays at `template v1`, so the owner edits one header row, not
every one. `contract_version` above is the newest of the tabs' versions. **2026-11-18, drop 2
(t12):** Candidates moves to `template v3`, seven report columns after `Summary` (§ Candidates).

## Rules

- **The template is a spreadsheet, copied.** `scripts/proofs/sheets_template.py build` makes it, as
  the service account, in a spreadsheet the user has shared; the user's working spreadsheet is a
  copy of it (File → Make a copy), which keeps the tabs and their ids, the formulas, the formats and
  the validation (t01's `compare`).
- **The spreadsheet's time zone is Kyiv** (File → Settings → Time zone: `(GMT+02:00) Kyiv`, which
  Sheets moves to +03:00 in summer; the API reads it back as `Europe/Kiev`). Every date and time the
  agent writes is a serial number in Kyiv time, and the template's formats show it; the lines in
  words say "Kyiv" as well.
- **The agent writes values only** — a number, a string, empty — in the cells this contract gives
  it, and nothing else: no format, no formula, never a cell on `Mine` (PRD AC-14). Strings are sent
  as strings, so a detail beginning with `=` stays text (AC-15).
- **The header row is the layout's proof.** Before writing a tab, the agent reads its header row
  from column A to the version cell and compares it with the names below, character for character:
  a column inserted, moved or renamed, a row inserted above the header, or a template of another
  version all show as a difference, and the tab is not written that cycle (AC-23). The data rows sit
  right under the header, with nothing between them for a row to be inserted into unnoticed;
  inserting rows *inside* the data is the one change the check cannot see, and the template says so
  in its header note.
- **The version cell** closes each header row with that tab's own version: `template v3` on
  Candidates, from candidates-additions drop 2 (2026-11-18; `v2` from drop 1, 2026-11-17);
  `template v1` on every other tab. A tab
  whose header row changes moves to its next version alone. A copy whose header still shows an
  older version reads as a changed layout, so the tab is passed over with "layout changed" on the
  Log tab rather than written into shifted columns, and the other tabs are written (Iter 6 AC-23,
  candidates-additions AC-17).
- **Each tab is written whole, in one request**: its lines above the table, its rows — every row as
  wide as the agent's columns — and the rest of its data range cleared, up to its row limit.
- **Tabs are found by id** (`sheets.*_tab_id` in the settings), so renaming a tab is harmless, and
  a tab no setting names is passed over. The template's ids, in its order of tabs: Positions `101`,
  Mine `106`, Calendar `105`, Scorecard `103`, Log `104`, Candidates `107`, Findings `108`, Rules
  `109`. `102` was the Congress tab's, retired (below), and is given to no other tab. A tab copied
  into the working spreadsheet from the template gets an id of its own there, which is the one the
  settings name.
- **A tab of Iter 5 without an id in the settings is passed over** — `candidates_tab_id`,
  `findings_tab_id`, `rules_tab_id` — and the run's own Log row says so; nothing fails, since the
  working spreadsheet has none of them until the owner adds them. So are the two added after them,
  `sold_tab_id` (ADR 0024) and `progress_tab_id` (ADR 0027). A tab of Iter 6 without one is
  still recorded as not written (AC-12).
- Text on the tabs is English, like the headers; numbers keep the spreadsheet's locale.

## The lines above a table

- **The freshness line**, `A1` on every tab: "Written [Mon 19 Oct 17:46 Kyiv] · next write by
  [18:55 Kyiv]" — the day shown when it is not the same day, as "next write by Mon 19 Oct 16:55
  Kyiv" on a Friday evening. On Positions it ends "· prices delayed about 15 minutes".
- **The collection line**, `A2` on the tabs that read the collection — Scorecard, Calendar
  (AC-10): "Collection finished [Mon 19 Oct 09:12 Kyiv]", with "— a source failed" when
  one did; or "Collection running since [Mon 19 Oct 06:30 Kyiv]: this tab shows what is stored so
  far"; or "Last collection was stopped before it finished: started [06:30], stopped [07:10]" —
  recorded as failed with no source failed: `systemctl stop`, its time limit, a crash; or "Last
  collection did not finish: started [06:30 Kyiv], last sign of life [07:10 Kyiv]"; or "No
  collection yet"; or "Disclosures not available yet: [why]". The Log tab reads a collection by the
  same rule.
- **A check line** says how a source fared, in AC-17's words: "[Source]: checked at [time Kyiv], N
  new since [previous check]" — N even when 0 — or "[Source]: last succeeded at [12 Oct 2026 06:40
  Kyiv]; latest failed at [19 Oct 2026 06:40 Kyiv]: [reason]", never "0 new" after a failure, both
  moments with their year since the last success may lie months back; or "[Source]: not collected
  since [12 Oct 2026]: [reason]"; or "[Source]: never checked".

## Positions

**From portfolio progress t08** (2026-12-05; ADR 0027) `Avg Cost` is the agent's — the broker's
average cost per share, commission included — not the template's formula over `Mine`. The header is
unchanged, so the tab stays at version 1 and the owner's copy needs nothing: the agent's values
replace the formula an older copy holds in `L`, row by row, as each row is written.

| Row | Holds | Written by |
|---|---|---|
| 1 | `A1`: the freshness line · `L1`: `TOTAL`, `M1`: the sum of `P&L $` | agent `A1` · template `L1:M1` |
| 2 | `A2`: the account line — empty, or "No holdings in the account" (the paper account's until ADR 0026), or "100 shown, N more not shown: the 100 nearest their stop" | agent |
| 3 | the header row, `A3:P3` | template |
| 4-103 | one row per holding — up to 100 | agent `A:L`, template `M:O` |

| Col | Header | Written by | Value | Template's format |
|---|---|---|---|---|
| A | `Symbol` | agent | the broker's symbol: `BRK B` | — |
| B | `Flag` | agent | `STOP TRIGGERED`, `WATCH`, `OK` or `NEW` (`CONTEXT.md`) | colours, by the user |
| C | `Dist%` | agent | a fraction: 0.017 for 1.7%; empty with no stop | `0.00%` |
| D | `Last` | agent | the last accepted price; empty with none yet | `0.00` |
| E | `Price at` | agent | the broker's time for it, a Kyiv date-time | `ddd d mmm hh:mm` |
| F | `Rec Stop` | agent | the recommended stop; empty with no peak | `0.00` |
| G | `Peak` | agent | the high-water mark; empty with none yet | `0.00` |
| H | `Trail %` | agent | the percent in force, a fraction: 0.08 for 8% | `0.00%` |
| I | `Qty` | agent | the quantity held | automatic |
| J | `Earnings` | agent | the next expected report, a Kyiv date; `no date` when the calendar lists none; `no calendar yet` before one is collected; `calendar not read this cycle` when `disclosures.db` could not be read (t09) | `ddd d mmm` |
| K | `Price note` | agent | empty, or `no new price: [why]`, or `no price yet` (AC-07), or `the broker gave no time for this price` (AC-09) | — |
| L | `Avg Cost` | agent | the broker's average cost per share, commission included (ADR 0027); from portfolio progress t08, in place of the template's formula over `Mine` | `0.00` |
| M | `P&L $` | template | `=IF(AND(ISNUMBER(D4),ISNUMBER(L4)),(D4-L4)*I4,"")` | `0.00` |
| N | `P&L %` | template | `=IF(AND(ISNUMBER(D4),ISNUMBER(L4),L4<>0),(D4-L4)/L4,"")` | `0.00%` |
| O | `Note` | template | `=IF($A4="","",IFERROR(INDEX(Mine!D:D,ROW_ON_MINE($A4)),""))` | — |
| P | `template v1` | template | the version cell | — |

`ROW_ON_MINE(x)` above stands for
`MATCH(KEY(x),ARRAYFORMULA(IF(ROW(Mine!A:A)=1,"",IFERROR(KEY(Mine!A:A),""))),0)` — the row on `Mine`
whose symbol is the same stock, on whole columns with row 1 left out: the header is never a stock,
and a range starting at row 2 slips to row 3 when a row goes in under the header. `KEY(x)` stands for
`UPPER(TRIM(REGEXREPLACE(REGEXREPLACE(x,"[./-]"," "),SPACES," ")))`, the agent's own rule for a
symbol (t04), so `BRK.B`, `brk-b` and `BRK B` are one stock to the template as to the agent. `SPACES`
is every character Python's `\s` matches, spelled out —
`"[\x{9}-\x{D}\x{1C}-\x{20}\x{85}\x{A0}\x{1680}\x{2000}-\x{200A}\x{2028}-\x{2029}\x{202F}\x{205F}\x{3000}]+"` —
since Sheets' own `\s` is the five ASCII spaces and it knows no `\p{Z}`: a symbol pasted with a
no-break space is one stock to both. The script writes the formulas out in full; Sheets has no
named functions through its API. The rows are ordered by `Dist%` from the lowest — a stock below its stop
first — and a holding without a stop last; beyond 100, the 100 nearest their stop are kept and `A2`
says how many more there are. The template's formulas are filled down to row 103.

## Congress — retired 2026-10-24

Retired with congressional trades themselves ([ADR 0019](../adr/0019-retire-congressional-trades.md),
Iter 6 t18). The agent no longer writes or reads it: no setting names it, its header row is not
checked, and nothing on it is cleared. The user may delete it from their copy of the template, and
should: kept, it shows its last rows and a "next write by" that never comes (the runbook's deploy
step for t18). Either way the other tabs are written as before. A template built from now
on (`scripts/proofs/sheets_template.py build`) has no such tab. Its layout — four lines, a header
row at `A5:J5`, up to 500 trades — is in this file's history up to commit `019e4e9`.

No remaining tab's header changed, so the contract stays at version 1 and `template v1` still closes
every header row (until Candidates' moved to `template v2` on 2026-11-17, § Rules).

## Scorecard

| Row | Holds | Written by |
|---|---|---|
| 1 | `A1`: the freshness line | agent |
| 2 | `A2`: the collection line | agent |
| 3 | the header row: `A3` `Scorecard`, `B3` `template v1` | template |
| 4-203 | `A`: the scorecard's lines as `make scorecard` prints them, one per row (AC-18) | agent |

The template sets column `A` in a fixed-width font, so the command's columns line up.

## Log

| Row | Holds | Written by |
|---|---|---|
| 1 | `A1`: the freshness line | agent |
| 2 | the header row, `A2:F2` | template |
| 3-502 | one row per event, the newest first — up to 500 (AC-16) | agent `A:E` |

| Col | Header | Value | Template's format |
|---|---|---|---|
| A | `Time` | a Kyiv date-time | `ddd d mmm hh:mm` |
| B | `Process` | `cycle`, `collection`, `selection` or `repair` — `selection` from Iter 5: a monthly selection made, failed with its reason (candidates AC-10), or still `RUNNING` three hours after it began | — |
| C | `Level` | `info`, `warning`, `error`, `critical` — the event's level in the catalogue | colours, by the user |
| D | `Event` | a name from the log event catalogue (`ARCHITECTURE.md` §11 R5) | — |
| E | `Detail` | the event in words, as text | — |
| F | `template v1` | the version cell | — |

## Calendar

| Row | Holds | Written by |
|---|---|---|
| 1 | `A1`: the freshness line | agent |
| 2 | `A2`: the collection line | agent |
| 3 | `A3`: "Dates are expected, not confirmed by the companies · from Alpha Vantage" — always (AC-19) | agent |
| 4 | `A4`: the earnings check line, then "· showing the calendar read [19 Oct 2026]" once a calendar is kept — after a failed check too, so the tab dates what is under it (AC-20) | agent |
| 5 | the header row, `A5:E5` | template |
| 6-105 | one row per holding — up to 100 | agent `A:D` |

| Col | Header | Value | Template's format |
|---|---|---|---|
| A | `Symbol` | the broker's symbol | — |
| B | `Next earnings` | a Kyiv date; `no date` when the calendar lists none; `no calendar yet` before one is collected | `ddd d mmm yyyy` |
| C | `Days` | days until it; empty with no date | `0` |
| D | `Time` | `before the open`, `after the close`, or empty | — |
| E | `template v1` | the version cell | — |

The soonest report first, a holding with `no date` last; "today" is the Kyiv date. Beyond 100, the
99 soonest are kept and the last row reads "[N] more holdings not shown" in `A`, the rest of it
empty.

## Candidates

The latest successful monthly selection, one row per candidate, the cheapest by P/E first
(candidates PRD AC-06, AC-07). The figures are the selection's, dated by their filings; the
portfolio column, the insiders' purchases and the next earnings date are worked out again every
cycle (AC-12). From candidates-additions drop 1, each row also shows the company's revenue growth
and its dividend (candidates-additions PRD AC-01 – AC-05), worked out on selection day; from drop 2,
its latest report's conclusion (AC-06 – AC-14), kept up to date by the daily watch while the rest of
the row stays the selection's (ADR 0025): the tab is at `template v3`.

| Row | Holds | Written by |
|---|---|---|
| 1 | `A1`: the freshness line | agent |
| 2 | `A2`: the selection line: "Selection made [7 Nov 2026 10:52 Kyiv] · next due [Sat 5 Dec 10:00 Kyiv]"; "No company passed this month's checks · Selection made …" when none did (AC-09); "No selection yet · next due …" before the first; "· the first, so no row is marked new" on the first list; "· this month's selection failed: [reason]" when an attempt newer than the one shown failed, which stays shown (AC-10) | agent |
| 3 | `A3`: the funnel, "Universe 3,012 → healthy 214 → priced 208 → reasonably priced 96 → shown 20 · median P/E 18.4 · median P/FCF 21.0"; empty before the first selection | agent |
| 4 | `A4`: the companies failing each check, and those failing it for want of a figure: "Failing each check (failed / unknown): return on capital 1,204 / 37 · …"; empty before the first selection | agent |
| 5 | `A5`: "Companies that passed established checks, cheapest first. Not advice, and not measured against the market." — always (AC-07) | agent |
| 6 | `A6`: what the portfolio column is measured from: "Portfolio column: holdings $20,000 at their last accepted prices · max per company 10% · max per industry 20%", with the holdings in no industry and those without a price yet; "Portfolio column: no rules set — type them on the Rules tab"; empty with no row | agent |
| 7 | the header row, `A7:AG7` | template |
| 8-107 | one row per candidate, by rank — up to 100, the settings' `candidates.rows` | agent `A:AF` |

| Col | Header | Value | Template's format |
|---|---|---|---|
| A | `Symbol` | the ticker, as the SEC's map has it | — |
| B | `Company` | the company's name, as the SEC has it, written as text (AC-14) | — |
| C | `Industry` | the SIC major group, number and name: `35 Industrial and commercial machinery and computer equipment`; `industry unknown` when the SEC gives no SIC | — |
| D | `Market value` | dollars: the price × the shares filed last (AC-04) | `$#,##0,,"M"` |
| E | `P/E` | the market value ÷ twelve months' net income; empty with none | `0.0` |
| F | `P/FCF` | the market value ÷ twelve months' free cash flow; empty with none | `0.0` |
| G | `Return on capital` | a fraction (T2) | `0.0%` |
| H | `Margin` | the latest operating margin, a fraction (T3) | `0.0%` |
| I | `Margin 5y avg` | its five-year average, a fraction | `0.0%` |
| J | `Net debt / EBITDA` | debt less cash ÷ operating income before depreciation and amortisation (T4); below 0 is net cash; `net cash` where those earnings are not given or not above zero, which net cash passes anyway | `0.0` |
| K | `FCF years` | the years of free cash flow above zero: `5 of 5` (T5) | — |
| L | `Revenue 1y` | revenue's growth over the last fiscal year, from the 10-Ks, a fraction (additions AC-04); `too few years` with no fiscal year a year before the latest, `unknown` with a revenue not given or not above zero (AC-05); empty on a row of a selection made before drop 1 | `0.0%` |
| M | `Revenue 3y/yr` | the compound average a year over the three fiscal years before the latest — the latest revenue over that of three years before, to the third root, less one — a fraction; `too few years` or `unknown`, as `L` | `0.0%` |
| N | `Growth` | `growing` when `M` is at least 10% a year (the settings' `candidates.growing_min_cagr`) and `L` is not below zero; `shrinking` when `M` is below zero; `steady` otherwise; empty when `L` or `M` is not a figure (AC-05); `from the next selection` on a row of a selection made before drop 1 | — |
| O | `Dividend` | `yes` — dividends paid to common holders over the last twelve months (AC-01); `yes · may include a one-off payment` — those twelve months more than 1.5 times the twelve before (`candidates.dividend_jump_ratio`); `yes · may have been cut` — the latest quarter's less than half the same quarter's a year before (`candidates.dividend_cut_ratio`), which wins when both hold (AC-03); `no` — the filings report none paid, or a total of zero (AC-02); `unknown` — the filings cannot say either way, never `no`; `from the next selection` on a row of a selection made before drop 1 | — |
| P | `Div yield` | with `yes`: those twelve months' dividends over the market value in `D`, a fraction; empty otherwise | `0.0%` |
| Q | `Warning signs` | `no warning sign, checked 7 Nov 2026`, the selection's day; `⚠ new warning sign` once one is found after it, listed on Findings (AC-11) | — |
| R | `Insider buys 90d` | its directors' and officers' open-market purchases over the last 90 days, from the collection, as context: `2 purchases by 1 insider`, `none`; `no collection yet`; `not read this cycle` | — |
| S | `Next earnings` | a Kyiv date; `no date`; `no calendar yet`; `calendar not read this cycle` — as on Positions | `ddd d mmm yyyy` |
| T | `Portfolio` | the candidate against the user's rules (AC-08): "industry [name] 8% of 20%, room ~$2,400 · not held, room ~$2,000", "held, 3% of 10%, room ~$1,400", "over" in place of a room once a limit is passed, `industry unknown`, `no rules set`. Never an amount to buy | — |
| U | `New` | `new` when the company was not among the selection's before; empty on the first list | — |
| V | `10-K` | the latest 10-K's address | — |
| W | `Newest filed` | the newest filing date among the figures used | `d mmm yyyy` |
| X | `Figures from` | every filing the figures came from, the newest first, with its accession number and the figures it gave: `10-Q filed 1 Aug 2026, 0000320193-26-000012: net income, free cash flow, dividends paid · 10-K filed …` (PRD N5; additions N7). The dividend's figures read `dividends paid`, `dividends paid the twelve months before`, `latest quarter's dividends`, `same quarter's dividends a year before`, or `no dividend reported` with the report that shows none; growth's are `revenue` | — |
| Y | `Summary` | Claude's two sentences from step 2 (AC-15); empty until then | — |
| Z | `Report` | the latest 10-Q or 10-K concluded, its day and the day its results were announced: `Q3 FY2026 · 10-Q filed 4 Nov 2026 · results announced 3 Nov 2026`, by the latest 8-K with item 2.02 — `(Alpha Vantage)` after the day when the source gave it, `announcement not found` with neither; `Q3 FY2026 · report filed 4 Nov 2026, figures not readable yet` while the SEC gives none of its figures (additions AC-12), `…, its figures not given` once its days are up; `no report read yet` before the selection or the watch has read one | — |
| AA | `EPS vs estimate` | earnings per share against the analysts' estimate, both Alpha Vantage's, the difference a fraction of the estimate's size, and its state: `1.12 against an estimate of 1.05, +6.7% · improved` — `improved` beyond 2% over (the settings' `candidates.eps_unchanged_within`), `worse` beyond 2% under, `unchanged` between (AC-06); no difference for an estimate of zero; `estimate pending`, or `result pending · estimate 1.05` once the estimate alone is known (AC-11); `no estimate`, `1.12 · no estimate`; `no result from the source · estimate 1.05` when its days ran out with the estimate alone | — |
| AB | `Revenue vs year ago` | revenue against the same quarter a year before: `+6.1% · improved` — beyond 1% (`candidates.revenue_unchanged_within`) — with `· 14 weeks against 13`, the two quarters' weeks, when they differ by five days or more (AC-09); `pending`, `unknown` | — |
| AC | `Margin vs year ago` | the operating margin against the same quarter a year before: `18.1% against 18.3%, -0.2 points · unchanged` — beyond half a point (`candidates.margin_unchanged_within_points`); `pending`, `unknown` | — |
| AD | `Improved` | `2 of 3 improved · not a recommendation` — always of 3, a fact pending or unknown not improved (AC-08) | — |
| AE | `Report figures from` | the filings the two facts' figures came from, as `Figures from` names them — a fourth quarter both the 10-K and the 10-Q it is the year less — and `EPS and its estimate: Alpha Vantage, read 5 Nov 2026` — `EPS` or `the estimate` alone when the source gave only one (AC-14) | — |
| AF | `Report link` | the report's address | — |
| AG | `template v3` | the version cell | — |

`Summary` is in the header from the start, so that step 2 changes no header row and needs no new
contract version.

**Template v2 — candidates-additions drop 1, 2026-11-17 (t04).** `Revenue 5y` (`L`, `0%`) is gone
from the tab — the selection's own five-year revenue check (T6) is unchanged, and its figures stay
in `Figures from` — and `Revenue 1y`, `Revenue 3y/yr`, `Growth`, `Dividend` and `Div yield` stand in
`L` to `P`; the columns after them moved four to the right, the header row from `A7:V7` to `A7:Z7`
and the agent's columns from `A:U` to `A:Y`, and the version cell reads `template v2`. The tab needs
26 columns, `A` to `Z`; a copy built from `template v1` has 22. Until the copy's header row reads as
above, character for character, the tab is passed over with "layout changed" on the Log tab, never
written into shifted columns, while the selection, the watch and the other tabs go on (additions
AC-17). Rows of a selection made before drop 1 have no dividend or growth: `Growth` and `Dividend`
read `from the next selection`, and `L`, `M` and `P` are empty.

**Template v3 — candidates-additions drop 2, 2026-11-18 (t12).** Seven report columns, `Report` to
`Report link`, stand after `Summary`, in `Z` to `AF`, so no column before them moves; the header row
grows from `A7:Z7` to `A7:AG7`, the agent's columns from `A:Y` to `A:AF`, and the version cell reads
`template v3`. The tab needs 33 columns, `A` to `AG`; a copy at `template v2` has 26. Until the
copy's header row reads as above, character for character, the tab is passed over with "layout
changed" on the Log tab (additions AC-17). All seven are text: no format. A row whose company has no
report concluded yet reads `no report read yet` in `Report`, the rest empty.

## Findings

What was found on the shown selection's candidates after it was made, the newest first (AC-05,
AC-11): a warning sign in a later filing, and from step 2 Claude's notes (AC-15).

| Row | Holds | Written by |
|---|---|---|
| 1 | `A1`: the freshness line | agent |
| 2 | `A2`: "Found since the selection of [7 Nov 2026], the newest first" — "…: 200 shown of 214" beyond the limit; "Nothing found since the selection of [7 Nov 2026]"; "No selection yet" | agent |
| 3 | the header row, `A3:H3` | template |
| 4-203 | one row per finding — up to 200 | agent `A:G` |

| Col | Header | Value | Template's format |
|---|---|---|---|
| A | `Symbol` | the candidate's ticker | — |
| B | `Kind` | `warning sign`, or from step 2 `note`; from candidates-additions drop 2 `report`, a new or changed report conclusion — its words in `C` from t12 | — |
| C | `What` | the finding in words, written as text (AC-14) | — |
| D | `Filing` | the address of the filing that shows it | — |
| E | `Filed` | that filing's date | `d mmm yyyy` |
| F | `Found` | when it was found, a Kyiv date-time | `ddd d mmm hh:mm` |
| G | `Quote` | the filing's own words it stands on, when there are any — every note has one (AC-16) | — |
| H | `template v1` | the version cell | — |

When the latest attempt at a selection failed, the tab goes on showing the findings of the one
shown on Candidates.

## Sold

The stocks watched after a sale (post-sale watch PRD AC-01, AC-12, AC-14; ADR 0024): one row each,
the nearest its re-entry level first, one not priced yet last. Since portfolio progress t06
(2026-12-13; ADR 0027) a stock begins here from its full sale as the broker's record shows it,
with the broker's price net of commission and its average cost; a price typed in `Sold at` on
`Mine` stands in when the record showed no sale, set against the broker's cost at the last reading.
It leaves when `no` is typed in its `Sold at`, when the stock is held again, or — begun from a price
typed — when that price is cleared. Prices are on the watch's current basis: a
split is allowed for. The suggested `Trail %` and `Stop` are worked out at the level, for a re-buy
there; never a number of shares.

| Row | Holds | Written by |
|---|---|---|
| 1 | `A1`: the freshness line, with "prices delayed about 15 minutes" | agent |
| 2 | `A2`: "[2] watched · re-entry at the low since the sale + 8% · suggestions, never orders"; "No stock watched: a stock sold in full is watched from the broker's sale" | agent |
| 3 | the header row, `A3:P3` | template |
| 4-53 | one row per watched stock — up to 50 | agent `A:O` |

| Col | Header | Value | Template's format |
|---|---|---|---|
| A | `Symbol` | the stock, as the broker spells it | — |
| B | `Sold` | the sale's New York day; for a price typed, the last reading's that listed it | `d mmm yyyy` |
| C | `Sold at` | the broker's sale price net of commission, or the one typed on `Mine`, split-adjusted | `0.00` |
| D | `Avg Cost` | the broker's average cost at the last reading that listed it (a watch begun before ADR 0027 keeps the cost typed then), split-adjusted | `0.00` |
| E | `Profit/share` | sale price less cost; below zero for a loss | `0.00` |
| F | `Low` | the low since the sale: the sale price, the session lows after its day, the prices read while watching | `0.00` |
| G | `Low on` | the day that low fell on, Kyiv's for a price read | `d mmm yyyy` |
| H | `Re-entry` | the low raised by the default trailing percent | `0.00` |
| I | `To level %` | how far the last price is below the level, of the last price; at or below 0 once reached | `0.00%` |
| J | `Last` | the last price read | `0.00` |
| K | `Price at` | the broker's time for it, Kyiv | `ddd d mmm hh:mm` |
| L | `Trail %` | the percent suggested for a re-buy at the level: the profit's, at most the default; the default when the profit is under 4% of the level or none | `0.0%` |
| M | `Stop` | where that percent puts the stop for a re-buy at the level | `0.00` |
| N | `Own risk` | of that stop's risk per share, the part beyond the profit: the user's own money; empty when none | `0.00` |
| O | `Status` | "watching", "level reached: told", "priced from the next cycle", "no price since …", with "a 2-for-1 split allowed for" and "hourly prices only" when they apply | — |
| P | `template v1` | the version cell | — |

## Progress

The account's progress (portfolio progress PRD AC-11 - AC-16, AC-19; ADR 0027): the total to set
beside the broker's statement, then three tables side by side under one header row, a blank column
between them — each stock, the verdict on each full sale, each session for the two charts — so a
phone shows the first from the left. Profit is trading profit at the close: the broker's realized
figure for each sale, and each holding's close less the broker's average cost, times its shares;
dividends, interest and fees other than commissions are not included, and `A2` says so. A session's
point is made by its last cycle and never changed; a session without one is a gap, never a zero.
Passed over while `sheets.progress_tab_id` is not set; the sales and points are still recorded.

Drop 1 (t11) wrote `A1` and `A2`; drop 2 (t16) writes the rest. Every cycle writes the tab from what
the session's last cycle stored, so the next day shows the same close until the next is made.

| Row | Holds | Written by |
|---|---|---|
| 1 | `A1`: the freshness line | agent |
| 2 | `A2`: "Profit at the close of [Mon 7 Dec 2026]: [120.40] $ = realized [20.40] $ (sales since [2 Mar 2026]) + held [100.00] $ · dividends, interest and fees not included"; before the first point, "No session closed yet: the first total comes with a session's last cycle, by [Mon 7 Dec 23:25 Kyiv] · dividends, interest and fees not included" | agent |
| 3 | `A3`: the stop sales' verdicts — "Stop sales: [2] fixed, saved [25.10] $ in all; [1] pending", "cost" for a loss, "none fixed yet" before the first, "No stop sale yet" with none, then "· [1] manual, [1] with the stop not known on the rows" when there are; or "No full sale yet: each gets a verdict [20] sessions after it" | agent |
| 4 | `A4`: the return beside the S&P 500 — "Return since [7 Dec 2026]: [+1.2%] · S&P 500 [+0.8%] over the same sessions · prices only", then "· [1] session left out of both — holdings changed with no trade seen, nothing held, or no S&P 500 close" when one was; before a second point, "Return beside the S&P 500: from the second session's close on · prices only, a purchase or a sale moving neither" | agent |
| 5 | the header row, `A5:U5` | template |
| 6-1005 | the three tables, each from row 6 — up to 1000 rows, the sessions the longest | agent `A:T` |

| Col | Header | Value | Template's format |
|---|---|---|---|
| A | `Stock` | each stock sold or held, the largest total first and the largest loss last | — |
| B | `Realized $` | its sales' realized profit to the last close, the broker's | `0.00` |
| C | `Held $` | at the last close: its close less the broker's average cost, times its shares; empty when not held | `0.00` |
| D | `Total $` | the two together | `0.00` |
| E |  | blank, between the tables | — |
| F | `Sold` | a full sale's New York day, the newest first | `d mmm yyyy` |
| G | `Stock` | the stock sold | — |
| H | `Qty` | the shares sold | `0.####` |
| I | `Sold at` | the price net of commission | `0.00` |
| J | `Kind` | "stop sale" — at or below the recommended stop of the reading before it, plus 1% — "manual", or "stop not known" | — |
| K | `Compared with` | the close of the 20th session after the sale, or the re-buy price if sooner; while pending, the last close; empty with none yet | `0.00` |
| L | `Verdict $` | `Sold at` less `Compared with`, times `Qty`: above zero the sale saved that much, below zero it cost it | `0.00` |
| M | `Status` | "fixed: close of [4 Jan 2027]", "fixed: bought back [9 Dec 2026]", "pending: [3] of 20 sessions" — the sessions passed since the sale — with ", no close yet" before one is known, and "· price typed" for a sale the broker did not show | — |
| N |  | blank, between the tables | — |
| O | `Session` | each session from the first point, the oldest first | `d mmm yyyy` |
| P | `Profit $` | realized and held together at its close; empty for a session without a point | `0.00` |
| Q | `Realized $` | every sale's realized profit to its close | `0.00` |
| R | `Held $` | the profit held at its close | `0.00` |
| S | `Return` | the holdings' return chained session by session since the first point, buying and selling moving it on no day; empty where a session's is not known | `0.0%` |
| T | `S&P 500` | SPY's price return over the same sessions | `0.0%` |
| U | `template v1` | the version cell | — |

**The two charts** are the template's, set once by the owner: *Profit by session*, a line of `P`
over `O`, from row 5; and *Return beside the S&P 500*, lines of `S` and `T` over `O`. An empty cell
is a gap: the charts do not draw a line across it ("Plot null values" off).

## Rules — the user's

The user's two portfolio rules (candidates PRD AC-08, AC-19), each a percent of the paper account's
holdings at market value, each optional.

| Row | A | B | C |
|---|---|---|---|
| 1 | `Rule` | `Percent` | `What it means` |
| 2 | `Max per company %` | the user's number, or empty | "The most one company may be of the paper account's holdings at market value. A plain number: 10 for 10%. Empty: no limit." |
| 3 | `Max per industry %` | the user's number, or empty | "The most one industry — the SIC's major group — may be of them. A plain number: 25 for 25%. Empty: no limit." |

The agent finds each label in column A, wherever it stands in it, and reads the cell beside it in
column B, once `B1` reads `Percent`: nothing else of the tab, and it never writes it (AC-19, ADR
0016). A label missing, or typed twice, leaves that rule as last read. The tab missing, or `B1`
reading anything else — a column inserted or moved between the labels and their values, which
would otherwise read an empty cell as a rule cleared — leaves both, with "layout changed". The template leaves `B2:B3`
in the automatic format, never a percentage, with a validation of 1 to 100 that says "10 for 10%":
a cell formatted as a percentage is read as a fraction, and the agent refuses a value below 1 with
the same words as on `Mine`. A cleared cell unsets its rule.

## Mine — the user's

| Col | Header | Typed by the user | Read by the agent |
|---|---|---|---|
| A | `Symbol` | the stock — `BRK B`, `brk.b`, either | **yes**, found by its header |
| B | `Avg Cost` | the real average cost, a number; no longer what `Positions` shows (ADR 0027) | no, since portfolio progress t07 (2026-12-13): the cost is the broker's |
| C | `Trail %` | the stock's own percent, a plain number: 12 for 12% | **yes**, found by its header |
| D | `Note` | anything | no |
| E | `Sold at` | for a stock sold: its price, when the broker's record showed no sale; or `no`, in any case, to stop its watch and begin none while it stands | **yes**, found by its header, of rows with something in it (ADR 0024, 0027) |

Row 1 holds the headers, rows below the stocks. The agent finds `Symbol` and `Trail %` by their
header text wherever they stand, and reads only those two columns (ADR 0016). The template leaves
`Trail %` in the automatic format, never a percentage, with a validation of 1 to 50 that refuses
anything else and says "12 for 12%": a cell formatted as a percentage is read as a fraction (sad.md
§6), and `12%` typed is `0.12`, which the validation refuses.

Nothing on `Mine` is the template's: Positions computes each symbol's key itself, so no column of
the user's can be broken by typing in it. Its formulas reach `Symbol` and `Note` by column — `Avg Cost` too until portfolio progress t08, when
`Positions`' cost became the agent's —, and Sheets carries them along when a column on `Mine` is inserted or moved, or a row inserted
anywhere — t01's proof, with `BRK B` held and `brk.b` typed on `Mine`, and `KEY` (KeyCorp) finding
its own row.
