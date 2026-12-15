---
status: Done
owner: "Owner"
updated_at: "2026-12-06"
stage: "08"
feature: post-sale-watch
---

# Data model — post-sale-watch

Two files change, each by one new version; no version already shipped is edited (ADR 0004).

## `state.db` version 8

```sql
-- The broker's own id of each holding, as read: what a quote of a sold stock is asked for by.
-- NULL on rows before this version.
ALTER TABLE positions_history ADD COLUMN instrument_id INTEGER;

-- One row a sale watched (PRD AC-01). Open while ended_at is NULL; kept once ended, for AC-07's
-- "the same sale price as the previous watch". Typed values are kept as typed; split_ratio says how
-- far later prices are restated, and every price column below is on the current basis.
CREATE TABLE sold_watches (
    account_id     TEXT NOT NULL,
    symbol         TEXT NOT NULL,             -- normalized, as Mine's symbols are compared
    sold_on        TEXT NOT NULL,             -- New York date of the last reading that listed it
    sale_price     REAL NOT NULL CHECK (sale_price > 0),   -- Sold at, as typed
    avg_cost       REAL NOT NULL CHECK (avg_cost > 0),     -- Avg Cost, as typed
    split_ratio    REAL NOT NULL DEFAULT 1 CHECK (split_ratio > 0), -- typed values ÷ this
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
    ended_why      TEXT CHECK (ended_why IS NULL OR ended_why IN ('CLEARED', 'HELD_AGAIN')),
    CHECK ((ended_at IS NULL) = (ended_why IS NULL)),
    PRIMARY KEY (account_id, symbol, sold_on)
);
CREATE UNIQUE INDEX sold_watches_open ON sold_watches (account_id, symbol) WHERE ended_at IS NULL;

-- What is told once about a sale price or its cost (AC-07, AC-07b), kept as "why: value" like
-- mine_refusals, which stays the trailing percent's: a symbol may have one of each.
CREATE TABLE sold_refusals (
    account_id TEXT NOT NULL,
    symbol     TEXT NOT NULL,
    value      TEXT NOT NULL,
    since      TEXT NOT NULL,                 -- UTC
    PRIMARY KEY (account_id, symbol)
);
```

Rules the code keeps (tested, not CHECKed, since they read other rows): `sold_on` is a day the
symbol was last listed; a new watch's `sale_price` differs from the account's last ended watch of
the symbol; the low is `min(sale_price / split_ratio, history_low, quote_low)`.

## `notifications.db` version 4

`messages.kind` gains two values, and SQLite cannot widen a CHECK, so the table is rebuilt:

- `REENTRY` — a signal (AC-02 - AC-04), once per sale day and low.
- `SOLD_WATCH` — a watch begun, a value waiting for the paper sale, a split allowed for, a stock
  unpriced for five sessions (AC-01, AC-07b, AC-08, AC-13).

`flags_delivered.message_id` points at `messages`, and dropping a table that rows still point at
fails at the commit even with the check deferred: renaming the copy back does not count as putting
the rows back. So `flags_delivered` is rebuilt with it — its copy points at the new `messages_v4`;
the old child goes first, then the old parent, which nothing points at any more; renaming
`messages_v4` rewrites the copy's reference to `messages`. Every column, CHECK and row keeps its
version-3 shape and id. A test migrates a version-3 file holding delivered flags and a message set
aside.

```sql
CREATE TABLE messages_v4 (
    id            INTEGER PRIMARY KEY,
    process       TEXT NOT NULL CHECK (process IN ('cycle', 'collection', 'selection')),
    kind          TEXT NOT NULL CHECK (kind IN (
                      'FLAG', 'HOLDINGS', 'PRICE_REFUSED', 'MINE_REFUSED', 'TRAIL_CHANGED',
                      'EARNINGS', 'RUN_FAILED', 'RUN_BACK', 'SELECTION', 'DAY_SUMMARY',
                      'REENTRY',            -- post-sale watch AC-02 - AC-04
                      'SOLD_WATCH')),       -- post-sale watch AC-01, AC-07b, AC-08, AC-13
    happened_at   TEXT NOT NULL,
    queued_at     TEXT NOT NULL,
    text          TEXT NOT NULL CHECK (length(text) BETWEEN 1 AND 4096),
    carries       TEXT CHECK (carries IS NULL OR (json_valid(carries)
                      AND kind IN ('FLAG', 'HOLDINGS', 'DAY_SUMMARY'))),
    once_key      TEXT UNIQUE,
    delivered_at  TEXT,
    attempts      INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    last_error    TEXT,
    set_aside_at  TEXT CHECK (set_aside_at IS NULL OR delivered_at IS NULL),
    set_aside_why TEXT CHECK ((set_aside_why IS NULL) = (set_aside_at IS NULL)
                              AND (set_aside_why IS NULL OR length(set_aside_why) > 0))
);
INSERT INTO messages_v4 (id, process, kind, happened_at, queued_at, text, carries, once_key,
                         delivered_at, attempts, last_error, set_aside_at, set_aside_why)
SELECT id, process, kind, happened_at, queued_at, text, carries, once_key,
       delivered_at, attempts, last_error, set_aside_at, set_aside_why
FROM messages;
CREATE TABLE flags_delivered_v4 (
    account_id    TEXT NOT NULL,
    symbol        TEXT NOT NULL,
    flag          TEXT NOT NULL CHECK (flag IN ('OK', 'WATCH', 'STOP TRIGGERED', 'NEW')),
    delivered_at  TEXT NOT NULL,
    message_id    INTEGER NOT NULL REFERENCES messages_v4(id),
    watch_told_on TEXT,
    PRIMARY KEY (account_id, symbol)
);
INSERT INTO flags_delivered_v4 (account_id, symbol, flag, delivered_at, message_id, watch_told_on)
SELECT account_id, symbol, flag, delivered_at, message_id, watch_told_on
FROM flags_delivered;
DROP TABLE flags_delivered;
DROP TABLE messages;
ALTER TABLE messages_v4 RENAME TO messages;
ALTER TABLE flags_delivered_v4 RENAME TO flags_delivered;
CREATE INDEX messages_waiting ON messages (id) WHERE delivered_at IS NULL;
```
