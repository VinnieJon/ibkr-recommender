---
module: signals
title: "Інсайдерські сигнали"
summary: "Щодня форми 4 SEC і ціни, мітки інсайдерів, результати сигналів, вердикт проти лінії й таблиця результатів."
owner: "Owner"
status: Living
updated_at: "2026-12-13"
---

# Insider signals

The module answers one question for the owner: do opportunistic insider purchases, once public, lead routine
ones of the same month and size class? Once a day the collection reads new Form 4s from the SEC and the prices
it needs, labels each insider, scores each signal's 30 days against its index fund, and stores a verdict
against the owner's pass/fail line. The owner reads it with `make scorecard` or on the Scorecard tab. Terms are
in [`CONTEXT.md`](../../../CONTEXT.md), from *insider purchase* to *method version*.

**Where it stands.** The line is +0.25% over 30 days. The last verdict the docs record (23 October 2026, method
version 2, 129 months) is *cannot tell yet*: a lead of −0.16% ± 1.10% on living companies. Nothing ranks
today's purchases: that waited on *works*. The verdict in force: `make scorecard` on the host.

## What it does

- **The daily collection** (`collect.py`, timer `trading-collect`, 04:30 Kyiv): one row in `collections`, one
  check per source — `sec`, `broker`, `prices`, `earnings`. A failed source is recorded and the rest go on.
- **SEC** (`sec/`): the quarterly insider data sets from 2013, the daily index since the last successful
  check, acceptance times, the ticker map (living or vanished), shares outstanding.
- **Prices:** the broker's daily history for living companies and the index funds SPY and IWM; the free
  source, Tiingo (`prices/`), for vanished companies and purchases the broker's bars cannot settle.
- **Scoring** (`scoring/`): labels, exclusions, sessions, signals, outcomes, margin, verdict — method
  version 2 on version 1's signals. No network, no database.
- **Verdicts** (`verdicts.py`): one snapshot — living companies only, and all — formed by every collection
  and every new line. `make set-line LINE=0.25` records a line after a typed `yes`; `make scorecard`
  prints the checks, the lines and the latest snapshot, and writes nothing.

## Boundaries

- No trade, no ranking, no position state: the collection never opens `state.db`, so it cannot fail a cycle.
- The earnings calendar: the collection runs its step and records the `earnings` check; the reader,
  `earnings/calendar.py`, and what the rows mean are [Candidates](../candidates/README.md)'s.
- The history read itself, its pacing and refusals: [Broker](../broker/README.md).
- The Scorecard, Log, Calendar and Candidates tabs and the collection's Telegram message are written by
  [Dashboard](../dashboard/README.md); this module gives the text and the records.
- HTTP and per-host pacing (`fetch/`), the store's code and migrations (`state/`), settings, backups:
  [Platform](../platform/README.md).
- Congressional trades are retired ([ADR 0019](../../adr/0019-retire-congressional-trades.md)): their two
  tables stay in `disclosures.db`, unread, and the House's documents under `data/archive/`.

## Code

- `src/trading_agent/collect.py` — the collection: orchestration, and what each step asks for — which
  companies need prices and from when, how long a vanished company is priced.
- `sec/`: `bulk.py`, `daily.py`, `form4.py`, `filing.py`, `edgar.py`, `acceptance.py`, `tickers.py`, `shares.py`;
  for the monthly selection also `bulk_facts.py`, `company_facts.py` and `share_class.py`, which the broker reads too.
- `prices/`: `tiingo.py` (`FreePrices`), `listings.py`.
- `scoring/`: `method.py` (the rules and the version), `labels.py`, `exclusions.py`, `sessions.py`,
  `size.py`, `as_traded.py`, `signals.py`, `margin.py`, `verdict.py`.
- `verdicts.py`, `set_line.py`, `scorecard.py`. It runs under `deploy/systemd/trading-collect.{service,timer}`, Platform's unit files.
- The store, `state/disclosure_store.py`, and the `DISCLOSURES_*` statements in `state/schema.py` are
  [Platform](../platform/README.md)'s code; the tables are this module's.

How it works — [architecture.md](architecture.md); tables — [data-model.md](data-model.md); what others use —
[contracts.md](contracts.md); tests and risks — [quality.md](quality.md); the host — runbook.md.
How it got here: [features/iter4-insider-signals/](features/iter4-insider-signals/).

## Data

`disclosures.db`, schema version 3 (`paths.disclosures_db`), a file and a migration chain of its own. The
collection writes it; `make set-line` adds lines; the monthly selection counts its free-source symbols there;
others only read. Tables: [data-model.md](data-model.md).

## Links

- [Broker](../broker/README.md): positions for the "held in the account" mark, and daily history.
- [Candidates](../candidates/README.md): the collection calls its earnings calendar; the selection uses
  `FreePrices`, sharing the month's symbols, and the SEC readers.
- [Dashboard](../dashboard/README.md): reads the scorecard, collections, the earnings calendar and recent
  purchases; queues the collection's failure or return; words the checks (`dashboard.lines`).
- [Stops](../stops/README.md): a watched stock's primary exchange, from `issuers`.
- [Platform](../platform/README.md): `fetch`, `state`, `config`, `backup`, `shutdown`.

## Decisions

- [ADR 0011](../../adr/0011-run-daily-collection-from-a-systemd-timer.md) — the collection runs from a timer
- [ADR 0012](../../adr/0012-read-daily-price-history-as-a-fourth-broker-method.md) — daily history as a broker read
- [ADR 0013](../../adr/0013-keep-disclosures-in-their-own-sqlite-file.md) — disclosures in their own file
- [ADR 0014](../../adr/0014-record-the-line-by-command-and-version-the-method-in-code.md) — line and method version
- [ADR 0018](../../adr/0018-judge-opportunistic-purchases-by-their-lead-over-routine-ones.md) — verdict on the lead
- [ADR 0019](../../adr/0019-retire-congressional-trades.md) — congressional trades retired, their rows kept
