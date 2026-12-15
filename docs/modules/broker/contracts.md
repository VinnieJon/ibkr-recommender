---
module: broker
owner: "Owner"
status: Living
updated_at: "2026-12-13"
---

# Брокер — contracts

No HTTP API: Python calls, models, two tables, one command. Its frame is [CLAUDE.md](../../../CLAUDE.md) rule 1: the connector has the five reads below and nothing else.

## The connector

`IbkrConnector(settings, *, client="cycle" | "collection" | "selection")` as `with … as broker:`; a second entry or a call outside it raises `RuntimeError`. Callers: `main`, `sold` (Стопи), `collect`, `selection`, `candidates.rank`, `session_close`.

| Read | Takes | Returns | Raises |
|---|---|---|---|
| `health_check()` | — | `None` once a round trip is answered | `BrokerNotReady(reason)` |
| `get_positions()` | — | `list[Position]`: the account's long stock positions | `BrokerNotReady` |
| `get_quote(instrument_id, *, previous_close=False)` | the broker's id, never a symbol | `Quote`; no price is an answer, logged `quote_unavailable` (`refused`, `no_price`, `read_budget_exhausted`); `close` only when asked and sent | `BrokerNotReady` on a lost connection |
| `get_daily_history(symbol, primary_exchange, since)` | the SEC's ticker, the broker's exchange (`NYSE`, `NASDAQ`, `AMEX`, `ARCA`), a New York date not in the future | `DailyHistory` from `since` or earlier to the last session | `HistoryRefused`, `HistoryFailed`, `BrokerNotReady`; `ValueError` for a future `since` |
| `get_fills()` | — | `FillsRecord` of the day, in execution-id order | never: `unread` says why it did not come |

**Errors.** Under `BrokerError`: `BrokerUnreachable` (no connection within the connect timeout), `BrokerNotReady`, `BrokerWrongAccount`, and `HistoryFailed` for the broker's own trouble, with `HistoryPaced` (asked too fast: no more history this run) and `HistoryTimedOut` (no answer: its callers weigh it). `HistoryRefused(reason)` refuses one stock and is no `BrokerError`: `no_listing`, `several_listings`, `no_history`, `no_permission`, `unknown_contract`. Both carry `instrument_id` once the listing was found. No data or no permission on `TRADES` alone refuses nothing.

## Models

`ibkr/models.py`: frozen, extra fields refused, no `ib_async` type in any field.

| Model | Fields |
|---|---|
| `Position` | `instrument_id` (the broker's contract id, a quote's only key), `symbol` (display only), `quantity` (fractional allowed), `average_cost`, `account_id` |
| `Quote` | `instrument_id`; `price` (None is an answer, NaN refused); `as_of` (the broker's zoned time, or None); `close` (previous close > 0 or None; on a dividend's day net of it) |
| `DailyHistory` | `instrument_id`, `symbol`, `primary_exchange`, `fetched_at` (the adjustment basis: bars of two fetches are never paired), `bars` oldest first |
| `HistoryBar` | `session`; `adj_open`, `adj_close` (splits and dividends); optional `split_open/high/low/close` (splits only, never as traded), `split_volume` (≥ 0) |
| `BrokerFill` | `execution_id`, `symbol`, `side` (`BUY`, `SELL`), `filled_at` (zoned), `quantity`, `price` (before commission), `commission`, `realized` (a sell's); the last two None until reported |
| `FillsRecord` | `fills`; `unreadable` (stocks not decided from the rest); `unread` (why it did not come; then no fills) |

Prices are judged at the peak gate of [Стопи](../stops/README.md), not here. Also given: `broker_exchange(name)`, `BROKER_EXCHANGES`: the SEC's exchange name as the broker spells it, or None.

## Sales

- `broker_sales.record_sales(store, run_id, settings, *, fills, holdings, kept, now)`: the sales new or changed; never raises for its own sake.
- `fills`, `sales` ([§ Data](architecture.md#data)), read through `ProgressStore` by Стопи (`latest_full_sales`) and [Таблиця й сповіщення](../dashboard/README.md).
- Log tab rows: `fills_unread`, `sale_recorded` (what the account did, never what to do), `sale_not_recorded`, `progress_step_failed`.

## What it takes

| Key | Default | Meaning |
|---|---|---|
| `broker.connect_timeout_s` | 30 | connecting and the health probe; past it the run fails |
| `broker.read_timeout_s` | 60 | the run's budget for positions and quotes; each history request's limit |
| `IBKR_ACCOUNT_ID` | — | the live `U…` or the paper `DU…` account; the example's placeholder is refused |
| `IBKR_GATEWAY_HOST`, `IBKR_GATEWAY_PORT` | `127.0.0.1`, 4002 | 4001 live (the tunnel), 4002 paper; an account on the other's port refused |
| `IBKR_CLIENT_ID`, `IBKR_COLLECTION_CLIENT_ID`, `IBKR_SELECTION_CLIENT_ID` | 42, 43, 44 | one per process, ≥ 1, distinct |
| `progress.stop_sale_within_pct` | 1.0 | read by the sales; Таблиця й сповіщення's key |

The `IBKR_*` keys live in `.env`; [Платформа](../platform/README.md) loads and checks them.

## The import command

`make import-statement FILE=<path>`: the account's CSV Activity Statement, stock trades in US dollars, ending before the broker's first day of fills. Exit 0 imported (`statement_imported`), 1 refused with nothing stored (`statement_refused`), 2 usage, 3 an unexpected error (`fatal`). A second run adds nothing.

Log events (`broker_*`, `quote_unavailable`, `fill*`, `history_*`, `sale*`, `statement_*`…): [log-events.md](../../contracts/log-events.md).
