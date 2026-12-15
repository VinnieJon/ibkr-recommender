---
module: stops
owner: "Owner"
status: Living
updated_at: "2026-12-13"
---

# Стопи — contracts

There is no HTTP API. The module gives functions, models and stored records to other modules, and two
commands. Two contracts it uses are system-wide: the Log tab's event names
([log-events.md](../../contracts/log-events.md)) and the spreadsheet's cells
([sheets-template.md](../../contracts/sheets-template.md)).

## Gives

| What | Who takes it |
|---|---|
| `trailing.recommend(peak, pct, last, new=)` → `Stop(stop, dist, flag)`; `stop_price` | `publish`, `notify.changes` |
| `trailing.resolve(...)` → `Outcome`: each holding's percent, its change or refusal | `main`, `publish`, `notify` |
| `Flag`; the gate's `Accepted`, `Refused`, `is_refused` | `dashboard`, `publish`, `notify` |
| `normalize_symbol`: `BRK.B`, `brk/b`, `BRK-B` → `BRK B`, the one way symbols are compared | most modules |
| `parse_percent`, `PERCENT_FORMAT_HINT`, `CellValue`, `MineRow` | `candidates.rules`, `sheets` |
| `reentry`: `WatchState`, `Plan`, `SoldCells`, `level`, `distance_pct`, `profit_per_share`, `suggest` | `dashboard.sold`, `notify`, `sheets` |
| `reentry.split_ratio`, `known_split`; `sold.exchanges_for`, `history_symbol` | `session_close` |
| `MarketReading.line(symbol, market)`, at most 95 characters; `READ_FLAGS` | `notify`: line 2 of a stop message |
| `StateStore` reads of peaks, percents, runs, events, changes, repairs; `SoldWatches.open` | `publish`, `notify` |

## Takes

| What | From |
|---|---|
| one `IbkrConnector` per cycle: `health_check`, `get_positions`, `get_fills`, `get_quote(id, previous_close=True)`, `get_daily_history` | [Брокер](../broker/README.md) |
| the full sales: `ProgressStore.latest_full_sales` (the `sales` table) | [Брокер](../broker/README.md) |
| `sheets.read_mine()`: Trail % rows, `Sold at` cells, or why unread | [Таблиця й сповіщення](../dashboard/README.md) |
| `PositionView` rows from `publish.position_views`, which `market.read_holdings` reads | [Таблиця й сповіщення](../dashboard/README.md) |
| the fund: `progress.benchmark_symbol`, `progress.benchmark_id` (SPY, 756733) | [Таблиця й сповіщення](../dashboard/README.md) |
| a new watch's exchange: `DisclosureStore.exchanges`, read-only | [Інсайдерські сигнали](../signals/README.md) |
| `secrets.ibkr_account_id`, `paths.state_db`, `paths.disclosures_db` | [Платформа](../platform/README.md) |

`Mine` is read and never written. Trail % takes 1-50 and a decimal comma. Below 1 is refused: a cell
formatted as a percentage reads 12% as 0.12. `Sold at` takes a price or `no`.

## Settings

Owned here, in `config/settings.yaml.example`:

| Key | Default | Bounds and meaning |
|---|---|---|
| `trailing.default_pct` | required (example 8.0) | 0.5-50 |
| `trailing.per_ticker_overrides` | `{}` | unused; entries left there are logged every cycle |
| `sold.profit_floor_pct` | 4.0 | (0, 50]: below this profit, as a % of the level, the default is suggested |
| `sold.typo_pct` | 20.0 | (0, 100]: a typed `Sold at` this far from the last price is refused |
| `sold.split_tolerance_pct` | 10.0 | (0, 50]: a history this far from the own price that day is a split |
| `sold.max_watches` | 20 | 1-50 |
| `sold.pricing_budget_s` | 60.0 | (0, 300]: seconds a cycle may spend pricing watches |
| `market.fall_pct` | 1.0 | 0.1-10, steps of 0.1: a smaller move down is no fall |
| `market.times` | 3.0 | 1-20, steps of 0.1: up to this multiple of the market's fall, "with the market" |

## Commands

- `python -m trading_agent.main`: one cycle. The unit runs it on the host; `make run` is for the
  development machine. Exit 0: every tab written. 1: the broker not read, nothing stored. 2: the
  reading stored, a tab not written. 3: a crash. 143: stopped by `SIGTERM`.
- `make repair-hwm SYMBOL=<ticker> PRICE=<value>`: lowers one open peak after a typed `yes`, without
  the broker. Exit 0: repaired or declined. 1: refused (`not_held`, `not_positive`,
  `not_below_peak`, `peak_changed`). 2: usage. 3: a crash, nothing repaired. It logs
  `repair_refused`, `repair_declined`, and `hwm_repaired` at critical level. It is never part of a
  cycle and cannot be reached from outside the host (ADR 0007).

## Log tab events

The cycle records these in `cycle_events`: `price_refused`, `mine_unread`, `mine_value_refused`,
`trailing_overrides_unused`, `positions_kept`, `positions_all_closed`, `positions_listed_again`,
`tabs_skipped`, `tab_not_written`, `watch_columns_unread`, `watch_begun`, `watch_changed`,
`watch_ended`, `watch_value_refused`, `watch_waiting`, `watch_split`, `watch_signalled`,
`watch_pricing_stopped`, `watches_not_decided`, and `reading_left_out` (once a New York day per
stock and reason). The `progress_*`, `fills_unread` and `sale_*` events belong to other modules.
