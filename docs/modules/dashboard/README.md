---
module: dashboard
title: "Таблиця й сповіщення"
summary: "Вкладки Google Sheets, сповіщення Telegram, сторож запусків, закриття сесії й прогрес портфеля проти S&P 500."
owner: "Owner"
status: Living
updated_at: "2026-12-13"
---

# Таблиця й сповіщення

How the agent speaks to the owner. Every cycle writes the dashboard — eight tabs of one Google
spreadsheet — and reads the two tabs the owner keeps. Every run (the cycle, the daily collection, the
monthly selection) ends by telling the owner what changed in one Telegram chat and reporting to an
outside watcher, Healthchecks.io, which alarms through its own bot when a report does not come. A
session's last cycle closes the session: verdicts on past sales and a point of profit and return
beside the S&P 500. Outbound only: nothing typed to the bot or on a tab is a command.

## The spreadsheet

| Tab | Shows | From |
|---|---|---|
| `Positions` | holdings: Flag, Dist%, price, stop, peak, Trail %, Qty, earnings, cost | [Стопи](../stops/README.md) |
| `Calendar` | each holding's next expected report | `disclosures.db` |
| `Scorecard` | `make scorecard`'s text | [Сигнали](../signals/README.md) |
| `Candidates`, `Findings` | the month's selection; warning signs found since | [Кандидати](../candidates/README.md) |
| `Sold` | stocks watched after a sale, the nearest its re-entry level first | [Стопи](../stops/README.md) |
| `Progress` | profit at the last close, stop sales' verdicts, return beside the S&P 500 | this module |
| `Log` | runs, cycle events, collections, selections, the outbox's state; newest first | all four databases |

The owner's tabs: `Mine` — the agent reads only `Symbol`, `Trail %` and `Sold at`; `Rules` — two
percent cells. `Інструкція` (sheetId 900) is the owner's guide in Ukrainian, written by hand; the
agent neither reads nor writes it. Cells, columns, row limits, versions:
[the template contract](../../contracts/sheets-template.md).

## Boundaries

- **A holding's stop, Flag and percent**, and which stocks are watched after a sale, are
  [Стопи](../stops/README.md)' (`trailing/`, `sold.py`, `reentry/`, `market/`). Its `main.py` runs
  the cycle and calls this module, which shows and tells what was decided.
- **The broker** is [Брокер](../broker/README.md)'s. Its `broker_sales.py` and `statement.py` store
  `fills` and `sales` with this module's pure rules (`progress/sales.py`, `progress/statement.py`);
  `session_close.py` asks for daily histories inside the cycle's one connection.
- **HTTP** goes through `fetch` ([Платформа](../platform/README.md)); only `sheets/` talks to Google
  itself, through `gspread`. The stores' code and the migrations are Platform's.
- **No process of its own** — no unit, timer or port: it is the last step of runs other modules own,
  so there is no `runbook.md` (operations under Links).
- It never writes `Mine` or `Rules`, a format or a formula, and reads nothing from the chat.

## Code

- `sheets/` — `api.py` (three Google calls, failures in three kinds), `client.py` (one cycle's use).
- `dashboard/` — pure tab builders, one file per tab; `layout.py` is the template contract as code;
  `cells`, `freshness`, `lines`, `words`, `view` are the words and numbers tabs and messages share.
- `publish.py` — what the tabs read from the stores; a holding's view; `Rules` recorded.
- `notify/` — `changes`, `messages`, `cycle`, `ending`, `telegram`, `watcher`, `schedule`,
  `holidays`, `kinds`; `unblock.py` is a command.
- `session_close.py` — the session's last cycle. `progress/` — pure rules: sales, the statement,
  verdicts, points, the chained return, each stock's share, NYSE sessions.
- Stores, their code in `state/`: `notification_store.py`, `progress_store.py`, the rules in `store.py`.

Parts and flows — [architecture.md](architecture.md); tables — [data-model.md](data-model.md); messages,
settings, what other modules call — [contracts.md](contracts.md); tests, limits, risks — [quality.md](quality.md).

## Data

`data/notifications.db` — the outbox, the Flags told, each run's standing with the watcher — and in
`state.db` the session points, their holdings, the sales' verdicts and the owner's rules:
[data-model.md](data-model.md). `disclosures.db`, `candidates.db` and, for the Log
tab, `notifications.db` are read read-only.

## Decisions

- [ADR 0016](../../adr/0016-write-one-spreadsheet-and-read-one-column-of-it.md) — values only; named cells read
- [ADR 0021](../../adr/0021-write-outbound-only-through-fetch-to-one-chat-and-one-watcher.md) — outbound only
- [ADR 0022](../../adr/0022-keep-notifications-in-their-own-sqlite-file.md) — notifications in their own SQLite file
- [ADR 0027](../../adr/0027-take-each-sale-from-the-brokers-record-of-fills.md) — sales from the broker's fills

0010, 0015, 0023 and 0024 shape single parts: [architecture.md](architecture.md) names them.

## Links

- `main.py` ([Стопи](../stops/README.md)) calls `session_close`, `publish`, `sheets`, `notify.cycle`;
  `collect.py` ([Сигнали](../signals/README.md)) and `selection.py` ([Кандидати](../candidates/README.md))
  end in `notify.ending.finish` with messages of their own.
- `market/holdings.py` takes `dashboard.view`; `scorecard.py` and `collect.py` take `dashboard.lines`.
- Operations in [`docs/runbook.md`](../../runbook.md): *The hourly cycle and the dashboard*, *The
  spreadsheet and its key*, *The key, every year*, *Notifications and the watcher*, *A message refused
  for good*, *Replacing a token or a key*, *The watcher's account, every year*.
