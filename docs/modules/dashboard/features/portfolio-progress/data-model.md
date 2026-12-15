---
status: Accepted
owner: "Owner"
updated_at: "2026-12-05"
stage: "08"
feature: portfolio-progress
---

# Data model — portfolio-progress

One file changes, by one new version; no version already shipped is edited (ADR 0004).
`notifications.db` keeps version 4: the sale is told inside the `HOLDINGS` message, whose kind
exists. Written from PRD.md, sad.md §4-§6 and ADR 0027; the owner delegated the stage on 2026-12-05.

```mermaid
erDiagram
  fills }o--|| sales : "sell fills make one sale; a re-buy's buy fill points at it"
  sales ||--o| sold_watches : "a full sale begins a watch (same key)"
  positions_history ||..o{ sales : "the last reading that listed the stock: cost, stop, quantity"
  session_points }o..|| fills : "a session's buys and sells are its flows"
  session_points ||--o{ point_holdings : "the holdings it was made from"
```

## `state.db` version 9

```sql
ALTER TABLE positions_history ADD COLUMN rec_stop REAL CHECK (rec_stop IS NULL OR rec_stop > 0);

CREATE TABLE fills (
    account_id   TEXT NOT NULL,
    fill_key     TEXT NOT NULL,              -- the broker's execution id, or the natural key
    natural_key  TEXT NOT NULL,              -- symbol|UTC second|quantity|price|#n (data-model.md)
    symbol       TEXT NOT NULL,              -- normalized, as Mine's symbols are compared
    side         TEXT NOT NULL CHECK (side IN ('BUY', 'SELL')),
    filled_at    TEXT NOT NULL,              -- UTC, to the second
    session      TEXT NOT NULL,              -- its New York date
    quantity     REAL NOT NULL CHECK (quantity > 0),
    price        REAL NOT NULL CHECK (price > 0),
    commission   REAL NOT NULL CHECK (commission >= 0),   -- the broker's, as a cost
    realized     REAL,                       -- the broker's realized profit; NULL for a buy
    source       TEXT NOT NULL CHECK (source IN ('BROKER', 'STATEMENT')),
    sold_on      TEXT,                       -- the sale it belongs to, or a re-buy ends; NULL else
    seen_at      TEXT NOT NULL,              -- UTC of the cycle or import that stored it
    PRIMARY KEY (account_id, fill_key)
);

CREATE UNIQUE INDEX fills_natural ON fills (account_id, natural_key);

CREATE INDEX fills_by_session ON fills (account_id, session);

CREATE TABLE sales (
    account_id     TEXT NOT NULL,
    symbol         TEXT NOT NULL,
    sold_on        TEXT NOT NULL,            -- New York date of its fills; typed: the day it left
    source         TEXT NOT NULL CHECK (source IN ('BROKER', 'STATEMENT', 'TYPED')),
    kind           TEXT NOT NULL CHECK (kind IN ('PART', 'FULL', 'BOUGHT_BACK')),
    quantity       REAL NOT NULL CHECK (quantity > 0),
    net_price      REAL NOT NULL CHECK (net_price > 0),   -- fills' weighted price less commissions
    commission     REAL NOT NULL CHECK (commission >= 0),
    realized       REAL NOT NULL,            -- the broker's figures summed; typed: computed, marked
    avg_cost       REAL CHECK (avg_cost IS NULL OR avg_cost > 0),     -- at the last listing reading
    held_before    REAL CHECK (held_before IS NULL OR held_before > 0),
    rec_stop       REAL CHECK (rec_stop IS NULL OR rec_stop > 0),     -- at that reading; NULL: unknown
    split_ratio    REAL NOT NULL DEFAULT 1 CHECK (split_ratio > 0),   -- the sale's prices / the history's
    rebuy_price    REAL CHECK (rebuy_price IS NULL OR rebuy_price > 0),
    rebuy_on       TEXT,
    pending_close  REAL CHECK (pending_close IS NULL OR pending_close > 0), -- last close shown
    pending_on     TEXT,
    verdict_price  REAL CHECK (verdict_price IS NULL OR verdict_price > 0),
    verdict        REAL,                     -- (net_price - verdict_price) x quantity
    verdict_on     TEXT,                     -- the session it was fixed
    first_seen_at  TEXT NOT NULL,            -- UTC
    CHECK ((verdict IS NULL) = (verdict_on IS NULL) AND (verdict IS NULL) = (verdict_price IS NULL)),
    CHECK ((rebuy_price IS NULL) = (rebuy_on IS NULL)),
    CHECK (kind <> 'BOUGHT_BACK' OR rebuy_price IS NOT NULL),
    CHECK (kind <> 'PART' OR rebuy_price IS NULL),
    CHECK ((pending_close IS NULL) = (pending_on IS NULL)),
    PRIMARY KEY (account_id, symbol, sold_on)
);

CREATE TABLE session_points (
    account_id      TEXT NOT NULL,
    session         TEXT NOT NULL,           -- New York date
    realized_total  REAL NOT NULL,           -- every sale's realized profit to this close
    held_profit     REAL NOT NULL,           -- sum of (close - broker's average cost) x quantity
    value_at_close  REAL NOT NULL CHECK (value_at_close >= 0),
    flows_in        REAL NOT NULL CHECK (flows_in >= 0),    -- the session's buys with commissions
    flows_out       REAL NOT NULL CHECK (flows_out >= 0),   -- its sells less commissions
    period_factor   REAL CHECK (period_factor IS NULL OR period_factor > 0),     -- NULL: not known
    benchmark_close REAL CHECK (benchmark_close IS NULL OR benchmark_close > 0), -- SPY, split-restated
    made_by         TEXT NOT NULL DEFAULT 'CYCLE' CHECK (made_by IN ('CYCLE', 'FILLED')),
    written_at      TEXT NOT NULL,           -- UTC
    PRIMARY KEY (account_id, session)
);

CREATE TABLE point_holdings (
    account_id   TEXT NOT NULL,
    session      TEXT NOT NULL,              -- the point's New York date
    symbol       TEXT NOT NULL,              -- normalized, as Mine's symbols are compared
    quantity     REAL NOT NULL CHECK (quantity > 0),
    avg_cost     REAL NOT NULL CHECK (avg_cost > 0),       -- the broker's, at that reading
    close_price  REAL NOT NULL CHECK (close_price > 0),    -- the price the point was made at
    PRIMARY KEY (account_id, session, symbol)
);
```

`point_holdings` (added with t11, before version 9 reached the host) keeps each holding a point was
made from, in the same transaction: the table of each stock reads its profit held at the last close
there (AC-13), and the next point compares its holdings with these to tell whether a fill explains
every change (AC-16). `made_by` tells a point the session's last cycle made from a point filled in
later from stored readings (t15); neither is ever rewritten.

`sold_watches` gains an end reason, `SWITCHED_OFF` (AC-08), and SQLite cannot widen a CHECK, so the
table is rebuilt in the same version with every column, CHECK, row and index of version 8; only the
end reason's list grows. Nothing points at it. The comments of `sale_price` and `avg_cost` now name the broker's values first.

```sql
CREATE TABLE sold_watches_v9 (
    account_id     TEXT NOT NULL,
    symbol         TEXT NOT NULL,             -- normalized, as Mine's symbols are compared
    sold_on        TEXT NOT NULL,             -- New York date of the last reading that listed it
    sale_price     REAL NOT NULL CHECK (sale_price > 0),   -- the broker's net, or Sold at typed
    avg_cost       REAL NOT NULL CHECK (avg_cost > 0),     -- the broker's, or Avg Cost typed
    split_ratio    REAL NOT NULL DEFAULT 1 CHECK (split_ratio > 0), -- those values / this
    instrument_id  INTEGER,                   -- from the readings, or the first history
    exchange       TEXT,                      -- from disclosures.db issuers; NULL: quotes only
    history_on     TEXT,                      -- New York date of the last history read
    history_low    REAL CHECK (history_low IS NULL OR history_low > 0),
    history_low_on TEXT,                      -- the session it fell on
    quote_low      REAL CHECK (quote_low IS NULL OR quote_low > 0),
    quote_low_at   TEXT,                      -- UTC
    last_price     REAL CHECK (last_price IS NULL OR last_price > 0),
    last_price_at  TEXT,                      -- UTC, the broker's time when it gave one
    signalled_low  REAL,                      -- the low the last signal was sent at (AC-05)
    unpriced_since TEXT,                      -- UTC of the first cycle in a row without a price
    started_at     TEXT NOT NULL,             -- UTC
    ended_at       TEXT,                      -- UTC
    ended_why      TEXT CHECK (ended_why IS NULL
                               OR ended_why IN ('CLEARED', 'HELD_AGAIN', 'SWITCHED_OFF')),
    CHECK ((ended_at IS NULL) = (ended_why IS NULL)),
    PRIMARY KEY (account_id, symbol, sold_on)
);
INSERT INTO sold_watches_v9 (account_id, symbol, sold_on, sale_price, avg_cost, split_ratio,
                             instrument_id, exchange, history_on, history_low, history_low_on,
                             quote_low, quote_low_at, last_price, last_price_at, signalled_low,
                             unpriced_since, started_at, ended_at, ended_why)
SELECT account_id, symbol, sold_on, sale_price, avg_cost, split_ratio, instrument_id, exchange,
       history_on, history_low, history_low_on, quote_low, quote_low_at, last_price,
       last_price_at, signalled_low, unpriced_since, started_at, ended_at, ended_why
FROM sold_watches;
DROP TABLE sold_watches;
ALTER TABLE sold_watches_v9 RENAME TO sold_watches;
CREATE UNIQUE INDEX sold_watches_open ON sold_watches (account_id, symbol)
    WHERE ended_at IS NULL;
```

## What each index serves

| Index | Query it serves |
|---|---|
| `fills` primary key | a cycle storing the day's fills: one already stored is skipped (AC-03, N4) |
| `fills_natural` | the import, and a broker fill the statement also holds: skipped (AC-09, N4) |
| `fills_by_session` | the session's last cycle summing its flows (AC-16) |
| `sales` primary key | the cycle merging a day's fills into its sale; the watch finding its sale |
| `session_points` primary key | the tab's chart, in session order |
| `point_holdings` primary key | the last point's holdings for the table of each stock; the previous point's for the next |

## Rules the code keeps

Tested, not CHECKed, since they read other rows or other files:
- A fill's `sold_on` names a sale of the same symbol, the sale's day for a sell, a day within its
  `progress.verdict_sessions` (20 by default) for a re-buy.
- **The natural key** is `SYMBOL|YYYY-MM-DDTHH:MM:SSZ|quantity|price|#n`: the symbol normalized; the
  fill's time in UTC, truncated to the second — a statement's local time converted first; quantity
  and price written to at most six decimals with trailing zeros dropped (`0.5`, `158.74`); and `#n`,
  the fill's place among fills with the same first four parts in its source, in the broker's
  execution-id order or the statement's row order. Two real fills in one second at one price are
  `#1` and `#2` in both sources, so each source's pair matches the other's.
- **A statement row is an order**, not an execution: its quantity the order's, its price the
  average. The statement is imported up to the day before the agent first reads the broker's own
  record of fills, so its rows and those fills never cover one day; their natural keys never meet.
  A past sale's holding before and after is counted back from the statement's own `Open Positions`,
  and its `avg_cost` is the broker's basis from the statement: the agent's readings before
  5 December 2026 are the paper account's.
- **One sale a stock a day:** a stock sold, bought back and sold again on one New York day is one
  sale of that day's sells; its realized profit is still the broker's figures summed, its kind the
  day's end state. Rare, and kept simple.
- A sale's `quantity`, `commission` and `realized` are its sell fills' sums; `net_price` is
  `(Σ quantity × price - commission) / quantity`. A typed sale has no fills and says so on the tab.
- A sale's `kind` changes only while its `sold_on` is the current New York day.
- A sale's `verdict_price` and `pending_close` are on the sale's own basis: a split-restated close
  times `split_ratio`, the sale's price that day over the history's close that day, read as the
  watch reads it — 2 after a 2-for-1 split (AC-15). A re-buy's price is as traded on its day.
- `period_factor` is `(value_at_close - flows_in + flows_out) / the previous point's value_at_close`,
  NULL when the session before had no point and the holdings changed between them, or when a holding
  changed with no fill to explain it; the S&P 500 line leaves out the same periods.
- Every money column is in dollars as the broker gives them; nothing is rounded before display.

## The way back

As every version: the copy `state.before-<tag>.db` made before the deploy (runbook, rollback plan
4g); version 9 is never undone in place.
