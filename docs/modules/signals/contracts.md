---
module: signals
owner: "Owner"
status: Living
updated_at: "2026-12-13"
---

# Insider signals — contracts

No HTTP API. The module gives three commands, a file others read, a few functions, the settings it owns, its log
events and the words of one message.

## Commands

- **`python -m trading_agent.collect`** — one collection ([architecture.md](architecture.md)), run by the unit
  `trading-collect`; `make collect` only on the development machine. Exits 0 when every source that is on
  succeeded, 1 when one failed, 3 on a crash, 143 when stopped.
- **`make set-line LINE=0.25`** — shows the line in force, asks for `yes`, then adds the line — percent over 30
  days, stored as 0.0025 — and a snapshot judged against it, in one transaction. Exits 0 recorded or declined; 1 a
  newer file, or the line changed while asked; 2 usage; 3 failed.
- **`make scorecard`** — prints each source's check line, the lines and the latest snapshot, times in Kyiv. Reads
  schema versions 1–3; never creates, migrates or writes the file. Exits 0; 1 no file yet, or another version; 3
  failed.

A line is never edited: a new one is added, and every verdict keeps the line it was judged against
([ADR 0014](../../adr/0014-record-the-line-by-command-and-version-the-method-in-code.md)).

## `disclosures.db` for others

| Reader | Reads | Through |
|---|---|---|
| [Dashboard](../dashboard/README.md), Scorecard tab | the command's own text | `scorecard.read`, `render` |
| Dashboard, Log tab | recent collections and their checks | `recent_collections` |
| Dashboard, Calendar tab | the earnings calendar and its check | `earnings_calendar`, `source_state` |
| Dashboard, Candidates tab | each company's recent purchases and insiders | `insider_buying` |
| [Stops](../stops/README.md): `sold.py`, `session_close.py` | a symbol's primary exchange | `exchanges` |
| [Candidates](../candidates/README.md): selection | the month's free-source symbols; adds its own | `FreePrices` |

The cycle's readers open the file read-only; one missing or not yet migrated is waited for, never
created (`disclosure_store.unreadable_reason`), and the tabs that need it say why.

## Code other modules call

- `prices.FreePrices.traded`, `Traded`, `NotPriced`, `PricingPaused` — Candidates: `selection.py`, `candidates/rank.py`.
- `sec.bulk_facts` (the SEC's two bulk files, one company at a time), `sec.company_facts`, `sec.tickers.Listing`,
  `sec.filing.why`, `sec.edgar.folder` — Candidates: `selection.py`, `candidates/`.
- `sec.share_class.share_class` — how the ticker map spells a share class: `candidates/universe.py`, and
  [Broker](../broker/README.md)'s `ibkr/connector.py`.
- `scorecard.read`, `scorecard.render` — Dashboard: `publish.py`.

## What it takes

- [Broker](../broker/README.md): `IbkrConnector(settings, client="collection")` — `health_check`, `get_positions`,
  `get_daily_history(symbol, primary_exchange, since)`; `HistoryRefused` with its reason, `HistoryTimedOut`,
  `HistoryFailed`, `BrokerError`.
- [Platform](../platform/README.md): `Fetcher` for every request, `FetchError`; `load_settings`, `setup_logging`,
  `stop_on_sigterm`; `DisclosureStore`, `apply_disclosures_migrations`.
- [Candidates](../candidates/README.md): `earnings.calendar.read_calendar`, `CalendarUnreadable`.
- [Dashboard](../dashboard/README.md): `dashboard.lines.SOURCE_NAMES`, `check_line`; `notify.ending.finish`,
  `notify.changes`, `notify.kinds`.

## Settings and secrets

In `config/settings.yaml` (shape: `config/settings.yaml.example`):

- `sec.contact_email` — required, an address the owner reads: the SEC gets it with every request.
  `sec.max_requests_per_s` — 5 by default, at most 10.
- `prices.plan` — `starter`, the free plan (50 requests an hour, 1,000 a day, 500 symbols a month), or `power`, the
  paid one, only while it is paid. `max_requests_per_hour`, `max_requests_per_day`, `max_symbols_per_month` may be
  set lower, never higher. The host runs `starter`.
- `sources.sec`, `.broker`, `.prices`, `.earnings` — `{enabled, reason}`; one switched off needs a reason.
  `earnings` stays off while `ALPHAVANTAGE_API_KEY` is missing.
- `paths.disclosures_db`.

In `.env`: `TIINGO_API_KEY` — sent in a header, never in a URL; `IBKR_COLLECTION_CLIENT_ID` — 43, the collection's
own broker client. `ALPHAVANTAGE_API_KEY` is [Candidates](../candidates/README.md)'s.

## The collection's message

`collect.queue_outcome` queues it in [Dashboard](../dashboard/README.md)'s outbox at the end of every run: each
failed check as "<source name> <reason in plain words>", joined by `; `, then the crash. Its kinds are
`check:<source>` and `crash`: a later failure in a row is told only when it brings a kind not yet told. The first
good collection after failures is told with how many failed and since when.

## Log events and tabs

- Events of `collect`, `sec`, `prices`, `verdicts` and `set_line`: [log-events.md](../../contracts/log-events.md),
  § Added by Iter 4; `fatal` for a crash. A test holds the catalogue to the code both ways.
- The Scorecard tab's cells: [sheets-template.md](../../contracts/sheets-template.md) § Scorecard.
