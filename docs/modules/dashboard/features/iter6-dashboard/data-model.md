---
status: Accepted
owner: "Owner"
reviewers: ["Owner (Tech Lead)"]
updated_at: "2026-10-18"
feature_size: M
stage: "08"
ticket: N/A
feature: iter6-dashboard
---

# Data model — iter6-dashboard

The contract for two schema changes, written by t03: **`state.db` version 5** — the percent in
force, its changes, the cycle's events and its publishing, the price's own time — and
**`disclosures.db` version 2** — the earnings calendar and the collection's sign of life. The statements below are what `src/trading_agent/state/schema.py` contains,
statement for statement; a test holds the two together, as for Iter 4's
[data-model.md](../../../signals/features/iter4-insider-signals/data-model.md), whose conventions apply unchanged: forward
only (ADR 0004, 0013), `TEXT` ISO 8601 UTC for moments and `YYYY-MM-DD` New York dates, a `CHECK`
only for an invariant that will not change, lists that may grow validated in code.

Written from the PRD §5 (its AC now in requirements.md), sad.md §5-§8 (in git:
`git show 021ffe6:docs/features/iter6-dashboard/sad.md`) and the review of PR #76.

## `state.db` version 5

```sql
-- The broker's own time for a price (ADR 0010: each delayed quote carries it), so the dashboard
-- shows when a price was, not when it was read: a Friday price read on a Monday holiday says Friday
-- (PRD AC-09). NULL on rows written before this version, and when the broker gives no time; only
-- with a price, as for the peak's below.
ALTER TABLE positions_history ADD COLUMN price_as_of TEXT
    CHECK (price_as_of IS NULL OR last_price IS NOT NULL);

-- The same for the last accepted price, the one a row without a fresh price shows (PRD AC-07). Only
-- with a price: a time alone would describe nothing.
ALTER TABLE hwm ADD COLUMN last_accepted_as_of TEXT
    CHECK (last_accepted_as_of IS NULL OR last_accepted_price IS NOT NULL);

-- The trailing percent each held position's stop is computed with, and where it came from — the
-- default in the settings or the user's `Mine` tab (ADR 0016, 0017). The bounds are the settings'
-- (config.MIN_TRAIL_PCT, MAX_TRAIL_PCT); `Mine`'s narrower ones are the calculator's (t04).
CREATE TABLE IF NOT EXISTS trail_in_force (
    account_id TEXT NOT NULL,
    symbol     TEXT NOT NULL,
    pct        REAL NOT NULL CHECK (pct >= 0.5 AND pct <= 50),
    source     TEXT NOT NULL CHECK (source IN ('DEFAULT', 'MINE')),
    since      TEXT NOT NULL,
    PRIMARY KEY (account_id, symbol)
);

-- The value last refused on `Mine` for a symbol — held or not, a typo included — kept while it stays
-- in the cell, so the refusal is recorded once (PRD AC-05), not eight times a day.
CREATE TABLE IF NOT EXISTS mine_refusals (
    account_id TEXT NOT NULL,
    symbol     TEXT NOT NULL,
    value      TEXT NOT NULL,
    since      TEXT NOT NULL,
    PRIMARY KEY (account_id, symbol)
);

-- Every change of a percent in force, with the stop before and after: a stop may fall only by such
-- a change or by a repair, and both leave a row (ADR 0017, as `hwm_repairs` for ADR 0007). A row is
-- a change of the percent or of where it comes from. The stops are NULL while the position has no
-- peak.
CREATE TABLE IF NOT EXISTS trail_changes (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    changed_at TEXT NOT NULL,
    run_id     INTEGER NOT NULL REFERENCES runs(id),
    account_id TEXT NOT NULL,
    symbol     TEXT NOT NULL,
    old_pct    REAL NOT NULL CHECK (old_pct >= 0.5 AND old_pct <= 50),
    old_source TEXT NOT NULL CHECK (old_source IN ('DEFAULT', 'MINE')),
    new_pct    REAL NOT NULL CHECK (new_pct >= 0.5 AND new_pct <= 50),
    new_source TEXT NOT NULL CHECK (new_source IN ('DEFAULT', 'MINE')),
    old_stop   REAL,
    new_stop   REAL,
    CHECK (old_pct <> new_pct OR old_source <> new_source)
);

-- What the cycle has to say on the Log tab beyond its run: a refused price, a percent changed or
-- refused, `Mine` not read, a tab not written (sad.md §8). `event` is a name from the log event
-- catalogue (ARCHITECTURE.md §11 R5), validated in code; `detail` is the row's text.
CREATE TABLE IF NOT EXISTS cycle_events (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL REFERENCES runs(id),
    at     TEXT NOT NULL,
    event  TEXT NOT NULL,
    level  TEXT NOT NULL CHECK (level IN ('info', 'warning', 'error', 'critical')),
    symbol TEXT,
    detail TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_cycle_events_at ON cycle_events(at);

-- How each tab fared in a run that got as far as publishing: a run whose reading was stored ends
-- OK when every tab was written and PARTIAL otherwise (sad.md §6). `tab` is validated in code.
CREATE TABLE IF NOT EXISTS run_tabs (
    run_id  INTEGER NOT NULL REFERENCES runs(id),
    tab     TEXT NOT NULL,
    outcome TEXT NOT NULL CHECK (outcome IN ('WRITTEN', 'NOT_WRITTEN')),
    reason  TEXT,
    PRIMARY KEY (run_id, tab),
    CHECK ((outcome = 'WRITTEN') = (reason IS NULL))
);
```

`runs.status` gains the value `PARTIAL` beside `RUNNING`, `OK` and `FAILED`. The column has no
`CHECK` — it never had one — so no statement changes it; the store validates it.

## `disclosures.db` version 2

```sql
-- The collection's last sign of life, written at least every five minutes while it runs (t13): a
-- collection killed without its handler — an oom-kill — stays RUNNING in its row, and only this
-- tells the dashboard it is dead rather than at work (sad.md §8).
ALTER TABLE collections ADD COLUMN alive_at TEXT;

-- The earnings calendar as last read from Alpha Vantage, replaced whole on each successful read
-- (sad.md §6). Every US company the source lists for three months; the cycle looks up the held ones.
-- `time_of_day` is the source's own word — `pre-market`, `post-market` — or NULL when it gives none,
-- validated in code since the source may add words. `read_on` is the New York date it was read. One
-- row per symbol and date: should the source list one twice, t13 keeps the first and counts the rest.
CREATE TABLE IF NOT EXISTS earnings_calendar (
    symbol             TEXT NOT NULL,
    report_date        TEXT NOT NULL,
    time_of_day        TEXT,
    fiscal_date_ending TEXT,
    read_on            TEXT NOT NULL,
    PRIMARY KEY (symbol, report_date)
);
```

## Readers and writers

From Iter 6 the hourly cycle reads `disclosures.db` while the daily collection may be writing it.
Both files keep SQLite's default journal, in which a reader waits for a writer's commit and a commit
waits for readers to finish; every connection now waits up to **30 seconds** for a lock
(`migrations.BUSY_TIMEOUT_S`), where the default was five. The cycle's reads take a second or less,
and the collection's commits a few seconds at most, so neither should time the other out; a cycle
that still cannot read leaves the tabs that need it as they were, with their due time passing
(t05, t09), and never fails for it.

Write-ahead logging was tried for this and taken out again before merging (the review of PR #81): it
keeps committed data in a `-wal` file beside the database, and the rollback plan restores the file
by copying it and backs it up with `tar` — a copy laid over a file whose stale `-wal` is replayed on
the next open does not roll back, and a backup without the `-wal` misses committed data. Changing
those procedures was more risk than a timeout.

## Rules the store keeps that a schema cannot

- `trail_in_force` holds a row per position currently held: a successful reading that no longer
  sees a position removes its row, in the transaction that closes the position, so a re-bought position starts on the default unless `Mine`
  says otherwise — even when `Mine` cannot be read that cycle (the review of PR #81).
- `mine_refusals` holds a row per symbol whose `Mine` value was refused and is still in the cell, as
  "why: value" — so the same value refused for another reason is new again; a row goes when the
  cell is cleared or holds a value that is taken. Two values for one symbol are one refusal.
- `hwm.last_accepted_as_of` moves with `last_accepted_price`: a price accepted with the broker's
  time takes that time, one without it leaves NULL, and a repair, which no broker priced, sets NULL.
- A `trail_changes` row and the `trail_in_force` update it describes are written in one
  transaction, with the run's other writes after its reading.
- `run_tabs` rows exist only for runs that reached publishing; a `FAILED` run has none.
