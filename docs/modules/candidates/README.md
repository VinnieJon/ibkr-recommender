---
module: candidates
title: "Кандидати"
summary: "Щомісячний добір компаній за якістю й розумною ціною з подань SEC: дивіденди, ріст, висновки звітів, дати звітів з Alpha Vantage."
owner: "Owner"
status: Living
updated_at: "2026-12-13"
---

# Кандидати

Once a month the agent checks the US companies listed on NYSE, Nasdaq and NYSE American against
established checks of quality and price, from SEC filings alone, and keeps the 20 cheapest that pass.
The owner reads them on the Candidates tab as companies to look into: not advice, and not measured
against the market ([ADR 0020](../../adr/0020-show-a-selection-whose-edge-is-not-measured.md)).
Every figure links to its filing, except earnings per share and its estimate, which come from Alpha
Vantage and say so ([ADR 0025](../../adr/0025-compare-a-candidates-earnings-with-an-outside-estimate.md)).
The module also holds the agent's two Alpha Vantage readers.

## What it does

- **The month's selection**, on its first Saturday at 10:00 Kyiv, and again on each of the next six
  days while none has succeeded. Stage 1 judges filings alone: the universe, the healthy checks, the
  warning signs. Stage 2 prices those that pass, holds them to two floors and the P/E and P/FCF
  medians, and keeps the first 20, cheapest P/E first. Each candidate gets its dividend and yield,
  its revenue growth with a *growth label*, and the *report conclusion* of its latest 10-Q or 10-K
  ([CONTEXT.md](../../../CONTEXT.md)).
- **The daily watch**, every other day at 10:00 Kyiv. A new restatement, auditor change or notice
  of late filing becomes a warning finding. A new 10-Q or 10-K, an amendment, or a figure or
  estimate still pending brings the report conclusion up to date; news becomes a `REPORT` finding.
- **Pure rules the hourly cycle calls:** the owner's two portfolio rules from the `Rules` tab; each
  candidate's portfolio column, the room under them; industry names from the SIC; when the next
  selection is due; the sizes a conclusion shows.
- **Alpha Vantage:** `earnings/calendar.py` reads the expected report dates of the next three
  months, asked once a day by the daily collection; `earnings/history.py` reads one ticker's
  reported EPS and its estimate, at most 22 requests a Kyiv day.

## Boundaries and links

- The tabs (Candidates, Findings, Calendar; the `Rules` read), the day summary's "Candidates
  reported" line and every message's wording: [Таблиця й сповіщення](../dashboard/README.md). The
  cycle reads `candidates.db` read-only. The selection never talks to Google; it queues and sends
  its own messages through that module's `notify`.
- `sec/` — the ticker map, a filing's folder and words, and the SEC readers the selection calls
  (`bulk_facts`, `company_facts`, `share_class`) — and the free price source `prices/`:
  [Інсайдерські сигнали](../signals/README.md). Its collection runs the calendar read as
  its `earnings` source, and shares the free source's 500 symbols a month, of which a selection
  takes at most `max_free_symbols` (100).
- The broker's daily history, on the selection's own client id: [Брокер](../broker/README.md).
- `fetch` (the one HTTP client; it paces and keys every request), the stores' code in `state/`,
  migrations, `make backup` and `make migrate`, the settings: [Платформа](../platform/README.md).
- It never opens `state.db`. Nothing here orders or sizes: the room under a rule is never an
  amount to buy ([ADR 0001](../../adr/0001-recommend-without-executing.md)). A conclusion never
  chooses, ranks or drops a candidate.
- Claude's notes on a candidate's 10-K are not built: the `NOTE` finding kind exists; nothing
  writes it.

## Code

- `src/trading_agent/selection.py` — the daily command: what is due, the selection's stages, the
  watch, exit codes, its messages. Orchestration only.
- `src/trading_agent/candidates/` — the rules, typed models in and out: `universe`, `figures`,
  `checks`, `going_concern`, `rank`, `dividends`, `growth`, `report`, `portfolio`, `rules`,
  `schedule`, `sic`. Only `going_concern` (a 10-K) and `rank` (prices) ask a source they are given.
- `src/trading_agent/earnings/` — `models` (`EarningsDate`), `calendar`, `history`.
- It runs under `deploy/systemd/trading-select.{service,timer}`, Platform's unit files.

How it is built — [architecture.md](architecture.md); its tables — [data-model.md](data-model.md);
what others rely on — [contracts.md](contracts.md); tests and risks — [quality.md](quality.md); the
host — runbook.md.

## Data

`data/candidates.db`, written only by the selection: selections, each universe's companies,
candidates, findings, report conclusions, estimates and every request for one. Beside it:
`earnings_calendar` in `disclosures.db`, which the collection writes, and about 3 GB of bulk files
in `data/tmp/` while a selection runs. All in [data-model.md](data-model.md). The rules in force in
`state.db` are the dashboard's to store ([its data](../dashboard/data-model.md)).

## Decisions

- [0020](../../adr/0020-show-a-selection-whose-edge-is-not-measured.md) — shown unmeasured, never beside a flag
- [0025](../../adr/0025-compare-a-candidates-earnings-with-an-outside-estimate.md) — EPS and estimate from AV
- [0013](../../adr/0013-keep-disclosures-in-their-own-sqlite-file.md) — `candidates.db` in its own file
- [0011](../../adr/0011-run-daily-collection-from-a-systemd-timer.md) — a daily systemd timer
- [0012](../../adr/0012-read-daily-price-history-as-a-fourth-broker-method.md) — the selection's prices
- [0016](../../adr/0016-write-one-spreadsheet-and-read-one-column-of-it.md) — values only; `Rules` read
