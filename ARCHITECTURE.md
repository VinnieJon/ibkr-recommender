---
status: Living
owner: "Owner"
updated_at: "2026-12-13"
---

# Trading Agent: the map of modules

A recommender for one investor. The agent reads the owner's live IBKR account through an IBKR user of
its own that cannot trade ([ADR 0026](docs/adr/0026-read-the-live-account-through-its-own-user.md)),
and public SEC filings. It writes recommendations to a Google Sheets dashboard and messages to a
Telegram chat. The owner places every trade by hand: no code path can place an order
([ADR 0001](docs/adr/0001-recommend-without-executing.md)). It runs on two small VPS: the main host
with the code, the SQLite files and three systemd timers, and a gateway host with IB Gateway only.
This file is only the map. Each module's details are in its home `docs/modules/<module>/`.

Quality goals, in order: **safety** (the agent cannot transact), **correctness of monotonic
state** (the peak only rises, save the recorded exceptions in `CONTEXT.md` § Invariants),
**auditability** (one run row per cycle, every refusal and change on the Log tab), **frugality** (one
user, SQLite, free sources first). How they are checked: [platform quality](docs/modules/platform/quality.md).

## Code layers

- `src/trading_agent/` — one Python package. Three entry points, each a systemd timer: the hourly
  **cycle** (`main.py`), the daily **collection** (`collect.py`), the monthly **selection**
  (`selection.py`). The rest are commands run by hand (`repair.py`, `set_line.py`, `scorecard.py`,
  `backup.py`, `rekey.py`, `statement.py`).
- Pure rules sit in their own packages with no input or output (`trailing/`, `reentry/`, `market/`,
  `scoring/`, `candidates/`); the processes call them and hand back what they decide.
- Raw SQL lives only in `state/`; outbound HTTP only in `fetch/`; the broker's library only in
  `ibkr/`; the spreadsheet's library only in `sheets/` ([platform quality](docs/modules/platform/quality.md)).
- `deploy/` — systemd units and the gateway host's files; `scripts/proofs/` — throwaway proofs.

## Modules

- [Broker](docs/modules/broker/README.md) — the read-only connector to the live account: positions,
  quotes with the previous close, daily history, the day's fills; the gateway host and its tunnel;
  sales from fills and the broker's statement. Code: `ibkr/`, `broker_sales.py`, `statement.py`,
  `deploy/gateway-host/`. ADR 0006, 0008, 0010, 0012, 0026, 0027, 0029.
- [Stops](docs/modules/stops/README.md) — the hourly cycle: each holding's peak, recommended stop
  and Flag, the repair of a peak, the watch after a sale, the market reading on stop messages.
  Code: `main.py`, `trailing/`, `repair.py`, `sold.py`, `reentry/`, `market/`. ADR 0003, 0007, 0015,
  0017, 0023, 0024, 0028.
- [Insider signals](docs/modules/signals/README.md) — the daily collection of SEC Form 4 filings and
  prices, insider labels, signal outcomes, the verdict against the pass/fail line, the scorecard.
  Code: `collect.py`, `sec/`, `prices/`, `scoring/`, `verdicts.py`. ADR 0011, 0013, 0014, 0018, 0019.
- [Candidates](docs/modules/candidates/README.md) — the monthly selection of companies by quality at
  a reasonable price, their dividends, growth and report conclusions, and the earnings dates.
  Code: `candidates/`, `selection.py`, `earnings/`. ADR 0020, 0025.
- [Dashboard and notifications](docs/modules/dashboard/README.md) — the spreadsheet's tabs, the
  Telegram messages and the run watcher, the session's close and the portfolio's progress beside
  the S&P 500. Code: `sheets/`, `dashboard/`, `notify/`, `publish.py`, `session_close.py`,
  `progress/`. ADR 0016, 0021, 0022, 0027.
- [Platform](docs/modules/platform/README.md) — settings, logging, shutdown, the SQLite stores and
  migrations, the HTTP client, systemd, the two hosts, backups. Code: `config.py`, `state/`,
  `fetch/`, `logging_setup.py`, `backup.py`, `rekey.py`, `deploy/`. ADR 0004, 0005, 0009.

## How the modules connect

- **Stops** run the cycle: they ask **Broker** for the reading in one connection, apply it to the
  peaks, and hand the rows to **Dashboard**, which writes the tabs and queues the messages.
- **Insider signals** and **Candidates** run on their own timers and write their own SQLite files;
  **Dashboard** reads them read-only for the Scorecard, Calendar and Candidates tabs.
- **Broker** turns the day's fills into sales; **Stops** start a watch from them, and **Dashboard**
  makes the session's progress point from them at the day's last cycle.
- **Platform** sits under all: `load_settings()`, the stores in `state/`, `fetch/` for every
  outbound request, the timers and the hosts.

Living contracts read by tests: the log events [docs/contracts/log-events.md](docs/contracts/log-events.md)
and the spreadsheet template [docs/contracts/sheets-template.md](docs/contracts/sheets-template.md).
Operations: [docs/runbook.md](docs/runbook.md).
Decisions: [the ADR index](docs/adr/README.md). Words: [the glossary](CONTEXT.md).
