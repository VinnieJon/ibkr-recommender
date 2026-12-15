---
module: dashboard
owner: "Owner"
status: Living
updated_at: "2026-12-13"
---

# Таблиця й сповіщення — contracts

No HTTP API. The module writes to three outside services, keeps one file, and gives the runs a few
functions. The spreadsheet's cells are [the template contract](../../contracts/sheets-template.md);
the event names the Log tab shows are [the log event catalogue](../../contracts/log-events.md).

## Outside systems

| System | What crosses | Bound by |
|---|---|---|
| Google Sheets: one spreadsheet, a service account's key, the spreadsheets scope only | per cycle: tab ids and sizes, header rows, then `Mine`'s `Symbol`, `Trail %`, `Sold at` and `Rules`' two cells in one read; one `batchUpdate` per tab | values only, in the template's ranges; never `Mine`, `Rules`, a format or a formula (ADR 0016, 0024, 0027) |
| Telegram Bot API: one bot, one chat | `sendMessage` only: `chat_id`, the text, link previews off, no parse mode | nothing read back, no updates, no webhook (ADR 0021) |
| Healthchecks.io: checks `trading-cycle`, `trading-collect`, `trading-select` | a ping by slug, then the check's timeout and grace through its API | alarms the owner through its own bot, `@HealthchecksBot`, when a deadline passes |

The chat and the watcher are reached only through `fetch`, which adds and masks the token and keys.

## Messages

Each is plain text: the development mark first when `notify.mark` is set; every time with its day, in
Kyiv; a price and a stop as Positions shows them; "next by" the next day summary's due time last; at
most 4,096 UTF-16 units and 60 symbols named a list. Outside text — a symbol, a reason, a typed
value — has its links broken. No message tells the owner to trade.

| Kind | Queued by | When | Told once by |
|---|---|---|---|
| `FLAG` | cycle | a Flag unlike the one told: to or from `STOP TRIGGERED`; into `WATCH` once a New York day; with the stop's proof and the market reading | the Flags told |
| `HOLDINGS` | cycle | holdings new or gone, a sale with the broker's price and profit; an empty reading kept or confirmed | the Flags told |
| `PRICE_REFUSED` | cycle | a price the gates refused | — |
| `MINE_REFUSED` | cycle | a `Trail %` or `Sold at` refused on `Mine` | `MINE`/`SOLD <symbol> <first refused>` |
| `TRAIL_CHANGED` | cycle | the owner's percent applied, from `trail_changes` | `TRAIL <symbol> <changed at>` |
| `EARNINGS` | cycle | a held company's report, from the second trading day before | `EARNINGS <symbol> <date>` |
| `SOLD_WATCH`, `REENTRY` | cycle | a watch begun, waiting, split or unpriced; its re-entry level reached | `WATCH …`, `REENTRY <symbol> <sale> <low>` |
| `RUN_FAILED`, `RUN_BACK` | each run | the first failure in a row, a failure of a new class; the first good run after | `processes` |
| `SELECTION` | selection | each failed try; the month's selection ready | `SELECTION <month> FAILED`/`READY <row>` |
| `DAY_SUMMARY` | cycle | after each weekday's last cycle, whatever its outcome | `SUMMARY <New York day>` |

A change is told until the chat confirms it, and is not queued again while it waits. A quiet day
sends one message, the summary. The rules behind each column: [data-model.md](data-model.md).

## Settings and secrets

- `sheets:` — the ten tab ids: `positions`, `scorecard`, `log`, `calendar`, `mine`, `candidates`,
  `findings`, `rules`, `sold`, `progress` (`*_tab_id`); the last five unset pass their tab over.
- `notify:` — `mark`, `usual_minutes` and `grace_minutes` per process, `budget_seconds` (1-15),
  `checks` (a slug per process, null: never reports).
- `progress:` — `verdict_sessions` (20), `stop_sale_within_pct` (1.0), `benchmark_symbol` and
  `benchmark_exchange` (SPY on ARCA), `benchmark_instrument_id` — the fund's broker id, by which
  [Стопи](../stops/README.md) also quote it for the market reading. `paths.notifications_db`.
- `.env`: `GOOGLE_SERVICE_ACCOUNT_JSON_PATH`, `SHEETS_SPREADSHEET_ID`, `TELEGRAM_BOT_TOKEN`,
  `TELEGRAM_CHAT_ID`, `HEALTHCHECKS_PING_KEY`, `HEALTHCHECKS_API_KEY`. Without the bot's two,
  notifications are off; without the watcher's two, or with no check named, runs never report.

## Code other modules call

| What | Who |
|---|---|
| `notify.ending.finish(process, settings, step)` — the last step of a run | `main.py`, `collect.py`, `selection.py` |
| `notify.cycle.queue_cycle`, `CycleReading`; `notify.kinds` failure classes | `main.py` |
| `notify.changes` (`failed`, `back`, `selection_*`), `notify.messages` | `collect.py`, `selection.py` |
| `publish` — `tab_builders`, `read_*`, `record_rules`, `position_views`, `stops_for_changes`, … | `main.py` |
| `sheets.connect`, `Sheets`, `NoSpreadsheet`: `read_mine()`, `read_rules()`, `write()` | `main.py` |
| `session_close.closing`, `price_close`, `close_session` | `main.py` |
| `progress.sales` (`sales_of`, `Fill`, `Sale`), `progress.statement.read_statement` | `broker_sales.py`, `statement.py` |
| `dashboard.view.PositionView`, `dashboard.lines`, `dashboard.cells`, `dashboard.words` | `market/`, `scorecard.py`, `collect.py`, `main.py` |

It takes `scorecard.render` ([Сигнали](../signals/README.md)), `candidates.rules`, `portfolio` and
`schedule` ([Кандидати](../candidates/README.md)), and the reading, percents, watch plan and market
readings `main.py` hands in ([Стопи](../stops/README.md)).

## Commands

- `make unblock-message ID=…` — sets aside one message the chat refused for good; run after
  `make backup DB=notifications`, between two runs, never inside one.
