---
module: broker
owner: "Owner"
status: Living
updated_at: "2026-12-13"
---

# Брокер — how it is built

## Parts

- **The gateway.** IB Gateway 10.50 under IBC 3.24.2 on a virtual display: live on the gateway host, reached through an SSH tunnel on `127.0.0.1:4001`; paper on the main host, 4002. IBC sets `ReadOnlyApi=yes` at every login (runbook.md).
- **The connection** (`IbkrConnector`, a context manager) connects with the process's client id (`cycle`, `collection`, `selection`), `readonly=True` and the account, fetching nothing at start-up but positions, then asks for delayed data (ADR 0010). Leaving it disconnects; nothing is kept between runs (ADR 0006).
- **Health** is a round trip (`reqCurrentTime`) within the connect timeout, never a socket flag.
- **Positions** come from what the gateway sent while connecting, after a check that the connection still stands, so an empty list means an empty account. Kept: the account's own long stock positions with finite numbers, one listing per symbol. The rest are passed over with `position_skipped`.
- **The read budget**, `broker.read_timeout_s`, starts at a run's first position or quote read and covers every quote after it, the watched stocks' and the fund's included. The time the fills take is given back to it.
- **A quote** is a stream by instrument id through `SMART`, cancelled once its last trade is in: at most 15 s or what is left of the budget, then up to 1 s more for the trade's time and, with `previous_close`, for the previous close (the waits overlap). A refusal ends the wait at once. At the deadline the price may be a midpoint; `as_of` is set only for a last trade with a zoned time.
- **Fills.** One request for the account's executions of the day, at most 7 s, then at most 3 s for the commission reports. A correction (`…01.02` of `…01.01`) replaces the fill; both are keyed `…01`. A fill of the account's stock that cannot be read makes that stock `unreadable`. The library's 0 realized profit counts as unset.
- **Daily history** resolves the one US-dollar stock listing of a ticker on its primary exchange (`BRK-B` asked as `BRK B`), then asks daily `ADJUSTED_LAST` and `TRADES` bars, whole years back to `since`, one request at a time, 1 s after the last answer, joined by New York session.
- **`broker_sales.record_sales`** runs after the reading is applied. An unread record is only told on the Log tab. Otherwise the unreadable stocks are told and left out, the rest stored as `BROKER`; then, unless the reading is an unconfirmed empty one (ADR 0023) or nothing was sold, `progress.sales.sales_of` decides the day's sales against each stock's last reading before its first sell and the holdings now. A sale new or changed is told (`sale_recorded`). An error is told as `progress_step_failed`; nothing here fails the cycle or touches a peak.
- **`statement.run`** parses the CSV with `progress.statement.read_statement`, refuses another account's statement or one reaching the broker's first day of fills, works every sale out, then stores the fills as `STATEMENT` and the sales. A past sale is set against the statement's holdings and cost basis; no watch begins from it.

## The cycle's reads

```mermaid
sequenceDiagram
    autonumber
    participant M as main (Стопи)
    participant C as IbkrConnector
    participant B as broker_sales
    participant S as state.db
    M->>C: enter (connect), health_check()
    M->>C: get_positions(), then get_fills()
    loop each holding
        M->>C: get_quote(id, previous_close=True)
    end
    M->>C: watched stocks: quotes, histories (sold.py)
    M->>C: get_quote(S&P 500 fund, previous_close=True)
    opt the session's last cycle
        M->>C: SPY's history; one per sale due a verdict
    end
    M->>C: exit: disconnect
    Note over M,S: the reading applied to the peaks (Стопи)
    M->>B: record_sales(fills, holdings, kept)
    B->>S: the day's fills; then each sale
```

A broker failure up to the holdings' quotes fails the run (ADR 0008); the later reads never do. The order is [Стопи](../stops/README.md)'s.

## Data

In `state.db`, written through `state/progress_store.py`: dollars as the broker gives them, times UTC to the second, days New York.

| Table | A row | Key | Written |
|---|---|---|---|
| `fills` | one fill: `side`, `quantity`, `price`, `commission`, `realized` (a sell's), `source` (`BROKER`, `STATEMENT`), `sold_on` | PK (`account_id`, `fill_key` = execution id or natural key); unique `natural_key`; index `session` | `store_fills`: once, with its report; a correction updates it |
| `sales` | a stock's sale on a day: `kind` (`PART`, `FULL`, `BOUGHT_BACK`), `quantity`, `net_price` (less commission), `commission`, `realized` (summed), `avg_cost`, `held_before`, `rec_stop` (last reading), `rebuy_price` | PK (`account_id`, `symbol`, `sold_on`) | `save_sale`, again only on its day, before a verdict; `pending_*`, `verdict*`, `split_ratio`: [Таблиця й сповіщення](../dashboard/README.md) |

- The natural key is `SYMBOL|YYYY-MM-DDTHH:MM:SSZ|quantity|price|#n`, so a fill from both sources is stored once. A statement must end before the broker's first session, so the two never cover one day.
- One sale per stock per day; its fills point at it through `fills.sold_on`.
- The schema allows `sales.source = 'TYPED'`; no code writes it today.
